"""Admin panel API: served by uvicorn inside the same event loop as the pipeline."""
import asyncio
import logging
import re
import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import policy, profiles
from .accounts import AUTONOMY
from .auth import ROLES, SESSION_DAYS, hash_password, make_token, parse_token, verify_password
from .config import EDITABLE, SECRET_FIELDS
from .publish import CAPTIONS, CHECKS, FIELDS, TESTS
from . import analytics, compilation
from .render import LAYOUTS
from .store import COST_SQL
from .titles import make_meta
from .twitch import category_streams

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .app import App

STATIC = Path(__file__).parent / "static"
MASK = "••••"
COOKIE = "lc_admin"


def mask(key: str, value):
    return MASK + str(value)[-4:] if key in SECRET_FIELDS and value else value


def unmask(new: dict, old: dict) -> dict:
    return {k: (old.get(k) if isinstance(v, str) and v.startswith(MASK) else v) for k, v in new.items()}


def status(app: "App") -> dict:
    now = time.time()
    s = app.s
    targets = []
    for t in app.store.targets():
        plan = app.publisher.plan(t)
        targets.append({"id": t["id"], "name": t["name"], "kind": t["kind"], "enabled": t["enabled"], "mode": t["mode"],
                        "project_id": t.get("project_id"),
                        "daily_limit": t["daily_limit"], "check_ok": t["check_ok"], **plan})
    channels = []
    for login, ch in sorted(app.channels.items(), key=lambda kv: -kv[1].stream.viewers):
        prof = app.profile(login)
        hist = list(ch.detector.history)[-300:]
        channels.append({
            "login": login, "name": ch.stream.display_name, "title": ch.stream.title, "game": ch.stream.game,
            "project_id": ch.project_id, "project_ids": ch.project_ids,
            "avatar": ch.stream.avatar, "viewers": ch.stream.viewers, "list": prof.get("list", "auto"),
            "since": ch.started, "buffered_s": len(ch.recorder.segments) * s.segment_seconds,
            "recording": now - ch.recorder.latest_wall < 15, "warming": now - ch.started < s.warmup_seconds,
            "score": round(ch.detector.last_score, 2), "chat_z": round(ch.detector.last_parts[0], 2),
            "audio_z": round(ch.detector.last_parts[1], 2), "threshold": round(ch.detector.threshold, 2),
            "chat_per_min": sum(1 for m in ch.chat.messages if m[0] > now - 60),
            "history": [[h[0], h[1]] for h in hist[::2]], "moments": list(ch.detector.moments),
            "preview_at": ch.last_preview,
        })
    day = app.store.row(
        "SELECT COUNT(*) AS clips, COALESCE(SUM(status = 'published'), 0) AS published, "
        "COALESCE(SUM(status = 'error'), 0) AS errors, COALESCE(SUM(duplicate_of IS NOT NULL), 0) AS duplicates "
        "FROM clips WHERE created_at > ?", now - 86400)
    pending = app.store.row(
        "SELECT COUNT(*) AS n FROM clips c WHERE status = 'ready' AND path IS NOT NULL AND created_at > ? AND NOT EXISTS "
        "(SELECT 1 FROM publications p WHERE p.clip_id = c.id)", now - 86400)["n"]
    posts = app.store.row("SELECT COUNT(*) AS n FROM publications WHERE status = 'done' AND done_at > ?",
                          now - 86400)["n"]
    by_project = {}
    for p in app.store.projects():
        d = app.store.row(
            "SELECT COUNT(*) AS clips, COALESCE(SUM(status = 'published'), 0) AS published, "
            "COALESCE(SUM(status = 'error'), 0) AS errors, COALESCE(SUM(duplicate_of IS NOT NULL), 0) AS duplicates "
            "FROM clips WHERE created_at > ? AND project_id = ?", now - 86400, p["id"])
        by_project[p["id"]] = {
            **d, "pending_review": app.store.row(
                "SELECT COUNT(*) AS n FROM clips c WHERE status = 'ready' AND path IS NOT NULL AND created_at > ? AND project_id = ? "
                "AND NOT EXISTS (SELECT 1 FROM publications p WHERE p.clip_id = c.id)", now - 86400, p["id"])["n"],
            "posts": app.store.row(
                "SELECT COUNT(*) AS n FROM publications p JOIN clips c ON c.id = p.clip_id WHERE p.status = 'done' "
                "AND p.done_at > ? AND c.project_id = ?", now - 86400, p["id"])["n"]}
    return {"ts": now, "projects": [{"id": p["id"], "name": p["name"]} for p in app.store.projects()],
            "by_project": by_project, "channels": channels, "trigger_score": s.trigger_score, "queue": app.queue.qsize(),
            "rendering": sorted(app.rendering), "publish_paused": s.publish_paused, "day": {**day, "posts": posts},
            "pending_review": pending, "targets": targets, "disk": app.monitor.disk(),
            "alerts": bool(s.alerts_chat_id), "auto_discover": s.auto_discover, "whitelist": s.whitelist}


def clip_virality(r: dict) -> float:
    j = r.get("judge") or {}
    return float(j["virality"]) if j.get("virality") is not None else min(100.0, 25 + (r.get("score") or 0) * 5)


def is_clean(r: dict) -> bool:
    """Judged by the AI, no clear risk (level 2+), no profanity and no ad banners: nothing obvious to fix before posting."""
    j, sf = r.get("judge") or {}, r.get("safety") or {}
    if j.get("virality") is None or j.get("banners"):
        return False
    return not sf.get("profanity") and not any(v.get("level", 0) >= 2 for v in (sf.get("categories") or {}).values())


KIND_LABELS = {"telegram": "Telegram", "vk": "VK", "youtube": "YouTube", "tiktok_bridge": "TikTok"}


def clean_nan(x):
    """JSON cannot carry NaN or infinity: an empty average anywhere in a report must not turn the whole page into a 500."""
    import math
    if isinstance(x, float):
        return None if math.isnan(x) or math.isinf(x) else x
    if isinstance(x, dict):
        return {k: clean_nan(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean_nan(v) for v in x]
    return x


def create_api(app: "App") -> FastAPI:
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    store = app.store
    owner_only = [(re.compile(r"^/api/(users|audit|alerts|bridge-token|bridge-info|bridge-import)"), None), (re.compile(r"^/api/(targets|projects|streamers|accounts)"), "write"),
                  (re.compile(r"^/api/settings"), "write")]

    def current_user(request: Request) -> dict | None:
        return parse_token(app.secret, request.cookies.get(COOKIE, ""), store.user)

    def require_owner(request: Request):
        if (request.state.user or {}).get("role") != "owner":
            raise HTTPException(403, "только для владельца")

    @api.middleware("http")
    async def auth(request: Request, call_next):
        path, method = request.url.path, request.method
        request.state.user = None
        if path.startswith("/api/bridge/"):
            given = hashlib.sha256(request.headers.get("authorization", "").removeprefix("Bearer ").encode()).hexdigest()
            stored = store.get_settings().get("_bridge_hash")
            if not stored or not hmac.compare_digest(given, stored):
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
            return await call_next(request)
        if (path.startswith("/api/") or path.startswith("/media/")) and path != "/api/login":
            user = request.state.user = current_user(request)
            if not user:
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
            if user["role"] != "owner":
                for rx, mode in owner_only:
                    if rx.match(path) and (mode is None or method != "GET"):
                        return JSONResponse({"detail": "только для владельца"}, status_code=403)
        response = await call_next(request)
        user = request.state.user
        if user and method in ("POST", "PUT", "PATCH", "DELETE") and path != "/api/logout" and response.status_code < 400:
            store.log(user, f"{method} {path}")
        return response

    @api.post("/api/bridge-token")
    async def bridge_token():
        """New token for the local bridge; shown once, only its hash is stored. The old token stops working."""
        import secrets
        token = "lcb_" + secrets.token_urlsafe(32)
        store.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", "_bridge_hash",
                      store._enc(json.dumps(hashlib.sha256(token.encode()).hexdigest())))
        return {"token": token}

    def bridges() -> dict:
        return kv_get("_bridges", {})

    def owned_accounts(bridge_id: str):
        """Account ids the named bridge reported; None for an old bridge that does not identify itself (it may take any job)."""
        if not bridge_id:
            return None
        return {str(a.get("id")) for a in (bridges().get(bridge_id) or {}).get("accounts", [])}

    @api.get("/api/bridge/next")
    def bridge_next(request: Request):
        bid = request.headers.get("x-bridge-id", "")[:60]
        return {"job": app.publisher.bridge_next(owned_accounts(bid))}

    @api.get("/api/bridge/video/{clip_id}")
    def bridge_video(clip_id: int, lang: str = "ru"):
        c = get_clip(clip_id)
        path = (Path(c["path"]).parent / "clip_en.mp4") if lang == "en" and c["path"] else Path(c["path"] or "")
        if not c["path"] or not path.exists():
            raise HTTPException(404)
        return FileResponse(path, media_type="video/mp4")

    def kv_get(key: str, default=None):
        return store.get_settings().get(key, default)

    def kv_set(key: str, value):
        store.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", key, store._enc(json.dumps(value)))

    @api.post("/api/bridge/state")
    def bridge_state(request: Request, body: dict = Body()):
        """Heartbeat from the bridge: DeadSouls accounts and health in, pending cancel requests out."""
        named = (request.headers.get("x-bridge-id") or body.get("bridge_id") or "")[:60]
        bid = named or "main"
        known = bridges()
        accounts = body.get("accounts") or []
        health = body.get("health") or {}
        if not accounts and health.get("error") and bid in known:
            accounts = known[bid].get("accounts", [])
        known[bid] = {"ts": time.time(), "accounts": accounts, "health": health}
        for old in [k for k, v in known.items() if time.time() - v["ts"] > 7 * 86400]:
            known.pop(old)
        kv_set("_bridges", known)
        kv_set("_bridge_state", {"ts": time.time(), "health": health, "accounts": [
            {**a, "bridge": b} for b, v in sorted(known.items()) for a in v["accounts"]]})
        # Reconcile publications whose bridge died mid-job: DeadSouls' own job list is the source of truth.
        for job in body.get("jobs") or []:
            if not job.get("id") or job.get("status") not in ("done", "failed", "cancelled"):
                continue
            pub = store.row("SELECT * FROM publications WHERE remote = ? AND status = 'publishing'", json.dumps(str(job["id"])))
            if not pub:
                continue
            if job["status"] == "done":
                store.update_publication(pub["id"], status="done", done_at=time.time(), error=None)
                store.update(pub["clip_id"], status="published")
                store.add_trace(pub["clip_id"], "publish", "DeadSouls завершил публикацию", "ok", target=pub["target_id"], job=str(job["id"]))
                app.publisher.note_outcome(pub["target_id"], True)
            else:
                err = "отменена в DeadSouls" if job["status"] == "cancelled" else f"{job.get('errorCode') or ''} {job.get('error') or 'ошибка'}"
                store.update_publication(pub["id"], status="error", error=err[:500], done_at=time.time())
                store.add_trace(pub["clip_id"], "publish", "DeadSouls не смог опубликовать", "error", target=pub["target_id"], job=str(job["id"]), error=err[:300])
                if job["status"] == "failed" and job.get("errorCode") != "job_failed":
                    app.publisher.note_outcome(pub["target_id"], False, err)
                # "job_failed" is DeadSouls' generic answer, and the post often did go out (it cannot close TikTok's "turn on notifications" window after publishing):
                # the outcome is decided after the profile check, see Publisher.retry_failed
        done = {int(i) for i in body.get("cancel_done") or []}
        pending = [i for i in kv_get("_bridge_cancel", []) if i not in done]
        mine = owned_accounts(named)
        for pub_id in done:
            pub = store.row("SELECT status FROM publications WHERE id = ?", pub_id)
            if pub and pub["status"] == "publishing":
                store.update_publication(pub_id, status="error", error="задача отменена в DeadSouls", done_at=time.time())
        kv_set("_bridge_cancel", pending)
        jobs = []
        for pub_id in pending:
            pub = store.row("SELECT p.remote, t.config FROM publications p JOIN targets t ON t.id = p.target_id WHERE p.id = ?", pub_id)
            if pub and pub["remote"] and (mine is None or str((pub["config"] or {}).get("account_id")) in mine):
                jobs.append({"pub_id": pub_id, "job_id": pub["remote"]})
        return {"cancel": jobs}

    @api.post("/api/bridge/{pub_id}/progress")
    def bridge_progress(pub_id: int, body: dict = Body()):
        if body.get("job_id"):
            store.update_publication(pub_id, remote=str(body["job_id"]))
        return {"ok": True}

    @api.post("/api/bridge/{pub_id}/result")
    def bridge_result(pub_id: int, body: dict = Body()):
        try:
            app.publisher.bridge_result(pub_id, bool(body.get("ok")), body.get("url"), body.get("error"),
                                        bool(body.get("retry")), body.get("job_id"))
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    @api.get("/api/accounts")
    def accounts(project: int = 0):
        """Every account (publishing target) with its lifecycle state and recent activity, in one table."""
        now = time.time()
        ds = {str(a.get("id")): a for a in (kv_get("_bridge_state") or {}).get("accounts", [])}
        out = []
        for t in store.targets(project_id=project):
            stats = store.row("SELECT COALESCE(SUM(status = 'done' AND done_at > ?), 0) AS day, COALESCE(SUM(status = 'done' AND done_at > ?), 0) AS week, "
                              "COALESCE(SUM(status = 'queued'), 0) AS queued FROM publications WHERE target_id = ?", now - 86400, now - 7 * 86400, t["id"])
            last = store.row("SELECT status, url, error, done_at FROM publications WHERE target_id = ? AND status IN ('done', 'error') "
                             "ORDER BY done_at DESC LIMIT 1", t["id"])
            remote = ds.get(str(t["config"].get("account_id"))) if t["kind"] == "tiktok_bridge" else None
            out.append({"id": t["id"], "name": t["name"], "kind": t["kind"], "project_id": t.get("project_id"), "enabled": t["enabled"],
                        "acct_state": t.get("acct_state") or "new", "note": t.get("note") or "", "error_streak": t.get("error_streak") or 0,
                        "daily_limit": t["daily_limit"], "day": stats["day"], "week": stats["week"], "queued": stats["queued"],
                        "last": last, "remote_status": (remote or {}).get("status"), "remote_group": (remote or {}).get("accountGroup"),
                        "health": app.account_agent.view(t, now), "advice": app.account_agent.open_advice(t["id"]),
                        "rubric": t.get("rubric") or {"name": "", "themes": [], "tags": []}, "exp_group": t.get("exp_group") or "", "lang": t.get("lang") or "ru"})
        return {"accounts": out, "themes": policy.THEMES}

    @api.get("/api/accounts/{target_id}/events")
    def account_events(target_id: int):
        rows = store.rows("SELECT id, ts, kind, text, auto, applied, dismissed FROM acct_events WHERE target_id = ? ORDER BY id DESC LIMIT 40", target_id)
        return {"events": rows, "health": app.account_agent.view(store.target(target_id) or {"id": target_id})}

    @api.post("/api/accounts/{target_id}/advice/{event_id}/{verb}")
    def account_advice(target_id: int, event_id: int, verb: str):
        ev = store.row("SELECT * FROM acct_events WHERE id = ? AND target_id = ? AND kind = 'advice'", event_id, target_id)
        if not ev or ev["applied"] or ev["dismissed"]:
            raise HTTPException(404, "совет уже обработан")
        if verb == "apply":
            app.account_agent.apply(target_id, json.loads(ev["action"] or "{}"), False, "по совету агента")
            store.execute("UPDATE acct_events SET applied = 1 WHERE id = ?", event_id)
        elif verb == "dismiss":
            store.execute("UPDATE acct_events SET dismissed = 1 WHERE id = ?", event_id)
        else:
            raise HTTPException(400, "apply | dismiss")
        return {"ok": True}

    @api.put("/api/accounts/{target_id}")
    def account_update(target_id: int, body: dict = Body()):
        if not store.target(target_id):
            raise HTTPException(404)
        fields = {}
        if "autonomy" in body:
            if body["autonomy"] not in AUTONOMY:
                raise HTTPException(400, "автономность: observe | suggest | act")
            fields["autonomy"] = body["autonomy"]
            app.account_agent.event(target_id, "note", f"Уровень автономности агента: {body['autonomy']}")
        if "acct_state" in body:
            if body["acct_state"] not in ("new", "ready", "paused", "limited", "banned"):
                raise HTTPException(400, "состояние: new | ready | paused | limited | banned")
            if body["acct_state"] != (store.target(target_id).get("acct_state") or "new"):
                app.account_agent.event(target_id, "state", f"Состояние изменено вручную: {body['acct_state']}")
            fields["acct_state"] = body["acct_state"]
            fields["error_streak"] = 0
        if "note" in body:
            fields["note"] = str(body["note"])[:500]
        if "lang" in body:
            if body["lang"] not in ("ru", "en"):
                raise HTTPException(400, "язык: ru | en")
            fields["lang"] = body["lang"]
            app.account_agent.event(target_id, "note", f"Язык контента аккаунта: {body['lang'].upper()}")
        if "exp_group" in body:
            fields["exp_group"] = str(body["exp_group"] or "").strip()[:20]
        if "rubric" in body:
            r = body["rubric"] or {}
            themes = [x for x in (r.get("themes") or []) if x in policy.THEMES]
            tags = [("#" + str(x).lstrip("#")).strip()[:40] for x in (r.get("tags") or []) if str(x).strip("# ")][:15]
            fields["rubric"] = {"name": str(r.get("name") or "").strip()[:60], "themes": themes, "tags": tags}
            pol = policy.normalize(store.target(target_id).get("policy"))
            pol["themes"] = {k: (1.0 if not themes or k in themes else 0.0) for k in policy.THEMES}
            fields["policy"] = pol
            app.account_agent.event(target_id, "note", f"Рубрика: «{fields['rubric']['name'] or 'без рубрики'}»"
                                    + (f", темы: {', '.join(policy.THEMES[x] for x in themes)}" if themes else ", все темы"))
        if "project_id" in body and int(body["project_id"]) != (store.target(target_id).get("project_id") or app.default_project_id):
            if not store.project(int(body["project_id"])):
                raise HTTPException(400, "проект не найден")
            if store.row("SELECT 1 AS x FROM publications WHERE target_id = ? AND status IN ('queued', 'publishing')", target_id):
                raise HTTPException(409, "у аккаунта есть публикации в очереди: дождитесь их или отмените, потом переносите в другой проект")
            fields["project_id"] = int(body["project_id"])
        store.update_target(target_id, **fields)
        return {"ok": True}

    @api.get("/api/bridge-info")
    def bridge_info():
        st = kv_get("_bridge_state") or {}
        known = {str(t["config"].get("account_id")): t["id"] for t in store.targets() if t["kind"] == "tiktok_bridge"}
        accounts = [{**a, "target_id": known.get(str(a.get("id")))} for a in st.get("accounts", [])]
        age = time.time() - st["ts"] if st.get("ts") else None
        pcs = [{"id": b, "online": time.time() - v["ts"] < 90, "last_ping": v["ts"], "accounts": len(v["accounts"]), "health": v["health"]}
               for b, v in sorted(bridges().items())]
        return {"online": age is not None and age < 90, "last_ping": st.get("ts"), "health": st.get("health"), "accounts": accounts, "bridges": pcs}

    @api.post("/api/bridge-import")
    def bridge_import(body: dict = Body(default={})):
        """One disabled target per DeadSouls account that does not have one yet, with careful default limits."""
        st = kv_get("_bridge_state") or {}
        known = {str(t["config"].get("account_id")) for t in store.targets() if t["kind"] == "tiktok_bridge"}
        made = 0
        for a in st.get("accounts", []):
            if str(a.get("id")) in known:
                continue
            tid = store.add_target(kind="tiktok_bridge", name=f"TikTok {a.get('name') or a['id']}", mode="manual", daily_limit=4,
                                   min_score=12, min_interval_min=120, config={"account_id": str(a["id"])},
                                   project_id=body.get("project_id") or None)
            store.update_target(tid, check_ok=1)
            made += 1
        return {"created": made}

    @api.patch("/api/publications/{pub_id}")
    def pub_manual_update(pub_id: int, body: dict = Body()):
        """Manual stats entry (TikTok has no stats in the DeadSouls API): views and the real post URL."""
        pub = store.row("SELECT id FROM publications WHERE id = ?", pub_id)
        if not pub:
            raise HTTPException(404)
        fields = {}
        if body.get("views") is not None:
            fields["views"] = max(0, int(body["views"]))
            fields["views_at"] = time.time()
        if body.get("url") is not None:
            fields["url"] = str(body["url"])[:500] or None
        if not fields:
            raise HTTPException(400, "нужно views или url")
        store.update_publication(pub_id, **fields)
        return {"ok": True}

    @api.get("/api/publications/views-template.csv")
    def views_template(project: int = 0, days: int = 4):
        """Posts that need view counts: fill the second column and upload the file back through the CSV import."""
        import csv
        import io

        rows = store.rows(
            "SELECT p.id, p.views, p.done_at, p.url, t.name AS account, c.title, c.login FROM publications p JOIN targets t ON t.id = p.target_id "
            "JOIN clips c ON c.id = p.clip_id WHERE p.status = 'done' AND p.done_at > ? AND t.kind != 'telegram'"
            + (" AND c.project_id = ?" if project else "") + " ORDER BY p.done_at DESC",
            time.time() - max(1, min(days, 30)) * 86400, *([project] if project else []))
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["pub_id", "views", "account", "posted_at_msk", "streamer", "title", "url"])
        for r in rows:
            w.writerow([r["id"], r["views"] if r["views"] is not None else "", r["account"], time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["done_at"] + 3 * 3600)),
                        r["login"], r["title"] or "", r["url"] or ""])
        return StreamingResponse(iter(["\ufeff" + buf.getvalue()]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": 'attachment; filename="views_template.csv"'})

    @api.get("/api/stats/calibration")
    def stats_calibration(days: int = 30, project: int = 0):
        """Does the AI judge's score predict real views? Compares the score with what mature posts actually got."""
        now = time.time()
        rows = store.rows(
            "SELECT p.views, c.judge, c.login FROM publications p JOIN clips c ON c.id = p.clip_id WHERE p.status = 'done' AND p.views IS NOT NULL "
            "AND p.done_at BETWEEN ? AND ? AND c.judge IS NOT NULL" + (" AND c.project_id = ?" if project else ""),
            now - max(1, min(days, 90)) * 86400, now - 86400, *([project] if project else []))
        pairs = [(float(r["judge"]["virality"]), r["views"], r["login"]) for r in rows if isinstance(r["judge"], dict) and r["judge"].get("virality") is not None]

        def ranks(xs):
            order = sorted(range(len(xs)), key=lambda i: xs[i])
            out = [0.0] * len(xs)
            for rank, i in enumerate(order):
                out[i] = rank
            return out

        corr = None
        if len(pairs) >= 3:
            a, b = ranks([p[0] for p in pairs]), ranks([p[1] for p in pairs])
            ma, mb = sum(a) / len(a), sum(b) / len(b)
            den = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
            corr = round(sum((x - ma) * (y - mb) for x, y in zip(a, b)) / den, 2) if den else None
        buckets = []
        for label, lo, hi in (("до 40", 0, 40), ("40–60", 40, 60), ("от 60", 60, 101)):
            xs = [p[1] for p in pairs if lo <= p[0] < hi]
            buckets.append({"label": label, "posts": len(xs), "avg_views": round(sum(xs) / len(xs)) if xs else None})
        verdict = ("мало данных: нужно хотя бы 20 постов с просмотрами" if len(pairs) < 20 or corr is None else
                   "судья хорошо предсказывает просмотры" if corr >= 0.3 else
                   "связь слабая: пересмотрите критерии судьи в профиле проекта" if corr >= 0.1 else
                   "судья не предсказывает просмотры: оценка сейчас не помогает отбору")
        return {"n": len(pairs), "correlation": corr, "buckets": buckets, "verdict": verdict}

    @api.post("/api/publications/import-views")
    def import_views(body: dict = Body()):
        """CSV with views: 'pub_id,views' or 'url,views' (one per line, header allowed)."""
        import csv
        import io

        updated, not_found = 0, []
        text = body.get("csv") or ""
        head = text.splitlines()[0] if text.strip() else ""
        for row in csv.reader(io.StringIO(text), delimiter=";" if head.count(";") > head.count(",") else ","):
            if len(row) < 2 or not row[1].strip().isdigit():
                continue
            key, views = row[0].strip(), int(row[1])
            pub = store.row("SELECT id FROM publications WHERE id = ?", int(key)) if key.isdigit() else                 store.row("SELECT id FROM publications WHERE url = ? ORDER BY id DESC LIMIT 1", key)
            if not pub:
                not_found.append(key)
                continue
            store.update_publication(pub["id"], views=views, views_at=time.time())
            updated += 1
        return {"updated": updated, "not_found": not_found[:50]}

    @api.post("/api/publications/{pub_id}/schedule")
    def pub_schedule(pub_id: int, body: dict = Body()):
        at = body.get("scheduled_at")
        if at is not None and not (time.time() < float(at) < time.time() + 29 * 86400):
            raise HTTPException(400, "время публикации: от сейчас до 29 дней вперёд")
        store.update_publication(pub_id, scheduled_at=float(at) if at else None)
        return {"ok": True}

    @api.post("/api/publications/{pub_id}/bridge-cancel")
    def pub_bridge_cancel(pub_id: int):
        pub = store.row("SELECT status FROM publications WHERE id = ?", pub_id)
        if not pub:
            raise HTTPException(404)
        if pub["status"] == "queued":
            store.execute("DELETE FROM publications WHERE id = ?", pub_id)
        elif pub["status"] == "publishing":
            kv_set("_bridge_cancel", sorted(set(kv_get("_bridge_cancel", [])) | {pub_id}))
        else:
            raise HTTPException(409, "эту публикацию уже нельзя отменить")
        return {"ok": True}

    @api.get("/healthz")
    async def healthz():
        return {"ok": True}

    @api.post("/api/login")
    async def login(request: Request, body: dict = Body()):
        login_name = str(body.get("login") or "admin").strip().lower()
        user = store.user_by_login(login_name)
        if not user or not user["active"] or not verify_password(str(body.get("password", "")), user["pw_hash"]):
            await asyncio.sleep(1)
            store.log(None, "login_failed", login_name)
            raise HTTPException(401, "неверный логин или пароль")
        store.update_user(user["id"], last_login_at=time.time())
        store.log(user, "login")
        resp = JSONResponse({"ok": True, "role": user["role"]})
        secure = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
        resp.set_cookie(COOKIE, make_token(app.secret, user["id"], user["pw_hash"]), max_age=SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=secure)
        return resp

    @api.post("/api/logout")
    async def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE)
        return resp

    @api.get("/api/me")
    async def me(request: Request):
        u = request.state.user
        return {"id": u["id"], "login": u["login"], "name": u["name"], "role": u["role"]}

    @api.post("/api/me/password")
    async def my_password(request: Request, body: dict = Body()):
        u = request.state.user
        if not verify_password(str(body.get("old", "")), u["pw_hash"]):
            raise HTTPException(400, "старый пароль неверен")
        new = str(body.get("new", ""))
        if len(new) < 8:
            raise HTTPException(400, "пароль не короче 8 символов")
        store.update_user(u["id"], pw_hash=hash_password(new))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE)
        return resp

    # ---- team (owner only, enforced in middleware) ----
    @api.get("/api/users")
    async def users():
        return store.users()

    @api.post("/api/users")
    async def add_user(body: dict = Body()):
        login_name = str(body.get("login", "")).strip().lower()
        password = str(body.get("password", ""))
        role = body.get("role", "moderator")
        if not re.fullmatch(r"[a-z0-9_.-]{3,32}", login_name):
            raise HTTPException(400, "логин: 3–32 символа, латиница, цифры и _ . -")
        if len(password) < 8:
            raise HTTPException(400, "пароль не короче 8 символов")
        if role not in ROLES:
            raise HTTPException(400, "роль: owner | moderator")
        if store.user_by_login(login_name):
            raise HTTPException(400, "такой логин уже есть")
        uid = store.add_user(login_name, str(body.get("name") or login_name)[:60], role, hash_password(password))
        return next(u for u in store.users() if u["id"] == uid)

    @api.put("/api/users/{user_id}")
    async def put_user(user_id: int, request: Request, body: dict = Body()):
        target = store.user(user_id)
        if not target:
            raise HTTPException(404, "пользователь не найден")
        fields = {}
        if "name" in body:
            fields["name"] = str(body["name"])[:60]
        if "role" in body:
            if body["role"] not in ROLES:
                raise HTTPException(400, "роль: owner | moderator")
            fields["role"] = body["role"]
        if "active" in body:
            fields["active"] = int(bool(body["active"]))
        if "password" in body and body["password"]:
            if len(str(body["password"])) < 8:
                raise HTTPException(400, "пароль не короче 8 символов")
            fields["pw_hash"] = hash_password(str(body["password"]))
        owners_left = [u for u in store.users() if u["role"] == "owner" and u["active"] and u["id"] != user_id]
        if (fields.get("role") == "moderator" or fields.get("active") == 0) and target["role"] == "owner" and not owners_left:
            raise HTTPException(400, "нельзя убрать последнего владельца")
        store.update_user(user_id, **fields)
        return next(u for u in store.users() if u["id"] == user_id)

    @api.get("/api/audit")
    async def audit(limit: int = 200, before: int = 0):
        return store.audit(limit, before)

    status_cache: list = [0.0, None]

    def status_cached() -> dict:
        """One status computation serves every open panel (it was recomputed per client every 2 seconds)."""
        if status_cache[1] is None or time.time() - status_cache[0] > 1.5:
            status_cache[1], status_cache[0] = status(app), time.time()
        return status_cache[1]

    @api.get("/api/status")
    def get_status():
        return status_cached()

    @api.get("/api/events")
    async def events(request: Request):
        async def gen():
            while not await request.is_disconnected():
                yield f"data: {json.dumps(await asyncio.to_thread(status_cached), ensure_ascii=False)}\n\n"
                await asyncio.sleep(2)
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # ---- clips ----
    def clip_out(c: dict, full: bool = False) -> dict:
        out = {k: v for k, v in c.items() if full or k not in ("transcript", "subs", "trace")}
        if not full and out.get("reasons"):
            out["reasons"] = {k: v for k, v in out["reasons"].items() if k not in ("hype", "chat_sample")}
        d = Path(c["path"]).parent if c["path"] else None
        out["has_file"] = bool(d and (d / "clip.mp4").exists())
        out["has_source"] = bool(c.get("src_path") and Path(c["src_path"]).exists())
        out["has_source_preview"] = bool(d and (d / "source.mp4").exists())
        out["has_review"] = bool(c.get("review_path") and Path(c["review_path"]).exists())
        out["has_preview"] = bool(d and (d / "preview.mp4").exists())
        out["publications"] = store.rows("SELECT * FROM publications WHERE clip_id = ? ORDER BY id", c["id"])
        prof = app.profile(c["login"])
        out["streamer"] = {"name": prof.get("display_name") or c["login"], "avatar": prof.get("avatar")}
        return out

    def get_clip(clip_id: int) -> dict:
        c = store.clip(clip_id)
        if not c:
            raise HTTPException(404, "клип не найден")
        return c

    LIST_COLS = ("id, login, score, title, status, created_at, manual, error, duplicate_of, version, updated_at, project_id, "
                 "path, meta, source")
    counts_cache: dict = {}
    brain_cache: dict = {}

    def clip_counts(project: int) -> dict:
        hit = counts_cache.get(project)
        if hit and time.time() - hit[0] < 5:
            return hit[1]
        row = store.row(
            "SELECT COALESCE(SUM(status = 'ready' AND path IS NOT NULL AND NOT EXISTS (SELECT 1 FROM publications p WHERE p.clip_id = clips.id)), 0) AS review, "
            "COALESCE(SUM(status = 'published'), 0) AS published, COALESCE(SUM(status = 'rejected'), 0) AS rejected, "
            "COALESCE(SUM(status = 'error'), 0) AS errors, COALESCE(SUM(status IN ('detected', 'rendering')), 0) AS processing, "
            "COALESCE(SUM(duplicate_of IS NOT NULL), 0) AS duplicates, COALESCE(SUM(status = 'expired'), 0) AS expired "
            "FROM clips WHERE created_at > ?" + (" AND project_id = ?" if project else ""),
            time.time() - 86400, *([project] if project else []))
        counts_cache[project] = (time.time(), row)
        return row

    def clip_list_item(c: dict, pubs: list[dict]) -> dict:
        out = {k: v for k, v in c.items() if k not in ("judge", "safety", "transcript", "path")}
        if isinstance(out.get("meta"), dict):
            out["meta"] = {"title": out["meta"].get("title")}
        out["has_file"] = bool(c.get("path") and os.path.exists(c["path"]))
        out["has_source"] = out["has_source_preview"] = False
        out["publications"] = [{"id": p["id"], "target_id": p["target_id"], "status": p["status"]} for p in pubs]
        prof = app.profile(c["login"])
        out["streamer"] = {"name": prof.get("display_name") or c["login"], "avatar": prof.get("avatar")}
        return out

    @api.get("/api/clips")
    def clips(view: str = "", login: str = "", limit: int = 40, before: int = 0, min_score: float = 0,
              sort: str = "new", project: int = 0, q: str = "", clean: int = 0):
        where, args = ["score >= ?"], [min_score]
        if project:
            where.append("project_id = ?")
            args.append(project)
        views = {
            "review": "status = 'ready' AND path IS NOT NULL AND NOT EXISTS (SELECT 1 FROM publications p WHERE p.clip_id = clips.id)",
            "published": "status = 'published'", "rejected": "status = 'rejected'", "errors": "status = 'error'",
            "processing": "status IN ('detected', 'rendering')", "duplicates": "duplicate_of IS NOT NULL",
            "expired": "status = 'expired'",
        }
        if view in views:
            where.append(views[view])
        if login:
            where.append("login = ?")
            args.append(login)
        if before:
            where.append("id < ?")
            args.append(before)
        order = "score DESC, id DESC" if sort == "score" else "id DESC"
        heavy = bool(clean or q.strip() or sort == "virality")
        cols = LIST_COLS + (", judge, safety, transcript" if heavy else "")
        rows = store.rows(f"SELECT {cols} FROM clips WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?", *args,
                          1500 if heavy else min(limit, 200))
        if q.strip():
            needle = q.strip().casefold()
            rows = [r for r in rows if needle in f"{r.get('title') or ''} {r['login']} {r.get('transcript') or ''}".casefold()]
        if clean:
            rows = [r for r in rows if is_clean(r)]
        if sort == "virality":
            rows.sort(key=lambda r: -clip_virality(r))
        rows = rows[:min(limit, 200)]
        pubs: dict[int, list] = {}
        for p in store.publications([r["id"] for r in rows]):
            pubs.setdefault(p["clip_id"], []).append(p)
        c = clip_counts(project)
        counts = {"review": c["review"], "published": c["published"], "rejected": c["rejected"], "errors": c["errors"],
                  "processing": c["processing"], "duplicates": c["duplicates"], "expired": c["expired"]}
        return {"items": [clip_list_item(r, pubs.get(r["id"], [])) for r in rows], "counts": counts}

    @api.get("/api/clips/{clip_id}")
    async def clip(clip_id: int):
        out = clip_out(get_clip(clip_id), full=True)
        out["posts"] = {t["id"]: app.publisher.post_for(t, out) for t in store.targets()}
        out["decisions"] = {t["id"]: policy.decide(t.get("policy"), out) for t in store.targets()}
        return out

    @api.patch("/api/clips/{clip_id}")
    async def edit_clip(clip_id: int, body: dict = Body()):
        c = get_clip(clip_id)
        meta = c["meta"] or {}
        for k, n in (("title", 100), ("description", 4000), ("overlay", 80)):
            if k in body and body[k] is not None:
                meta[k] = str(body[k])[:n]
        store.update(clip_id, meta=meta, title=meta.get("title"))
        return await clip(clip_id)

    @api.post("/api/clips/{clip_id}/retitle")
    async def retitle(clip_id: int):
        c = get_clip(clip_id)
        prof = app.profile(c["login"])
        meta = await make_meta(app.http, app.s, c["login"], prof.get("display_name") or c["login"],
                               c.get("stream_title") or "", c["transcript"] or "", (c["reasons"] or {}).get("chat_sample", []),
                               app.project_ctx(c.get("project_id")))
        store.update(clip_id, meta={**(c["meta"] or {}), "title": meta["title"], "description": meta["description"]},
                     title=meta["title"])
        return await clip(clip_id)

    @api.post("/api/clips/{clip_id}/render")
    async def rerender(clip_id: int, body: dict = Body()):
        c = get_clip(clip_id)
        if not c["src_path"] or not Path(c["src_path"]).exists():
            raise HTTPException(400, "исходник уже удалён: менять можно только заголовок и описание")
        if c["status"] in ("detected", "rendering"):
            raise HTTPException(409, "клип уже собирается")
        e = dict(c["edit"] or {})
        dur = c["src_duration"] or 0
        ts, te = float(body.get("trim_start", e["trim_start"])), float(body.get("trim_end", e["trim_end"]))
        ts, te = max(0.0, ts), min(dur, te)
        if te - ts < 3:
            raise HTTPException(400, "клип короче 3 секунд")
        if te - ts > 90:
            raise HTTPException(400, "клип длиннее 90 секунд")
        e.update(trim_start=round(ts, 2), trim_end=round(te, 2))
        for k in ("overlay", "subtitles", "layout", "facecam"):
            if k in body:
                e[k] = body[k]
        if e.get("layout") and e["layout"] not in LAYOUTS:
            raise HTTPException(400, "неизвестная раскладка")
        if "subs" in body:
            store.update(clip_id, subs=[{"start": float(x["start"]), "end": float(x["end"]), "text": str(x["text"])}
                                        for x in body["subs"]])
        if "overlay" in body:
            store.update(clip_id, meta={**(c["meta"] or {}), "overlay": body["overlay"]})
        app.rerender(clip_id, e)
        return await clip(clip_id)

    @api.post("/api/clips/{clip_id}/publish")
    async def publish_clip(clip_id: int, target_ids: list[int] = Body(default=[], embed=True), carousel: int = Body(0, embed=True)):
        """target_ids: accounts picked by hand; carousel: N more accounts chosen automatically, in the round (the one that posted longest ago first)."""
        c = get_clip(clip_id)
        if not c["path"]:
            raise HTTPException(400, "файл клипа уже удалён")
        if carousel > 0:
            picked = app.publisher.carousel_pick(c.get("project_id"), min(carousel, 20), exclude=set(target_ids), clip_id=clip_id, login=c["login"])
            if not picked and not target_ids:
                raise HTTPException(400, "нет подходящих аккаунтов: все на паузе, исчерпали лимит или в тихих часах")
            target_ids = [*target_ids, *picked]
        for tid in target_ids:
            store.add_trace(clip_id, "moderation", f"Отправлен на публикацию: {(store.target(tid) or {}).get('name', tid)}", "queue", target=tid)
            if not store.add_publication(clip_id, tid):
                store.execute("UPDATE publications SET status = 'queued', error = NULL, created_at = ? "
                              "WHERE clip_id = ? AND target_id = ? AND status IN ('error', 'deleted')",
                              time.time(), clip_id, tid)
        if c["status"] == "rejected":
            store.update(clip_id, status="ready")
        return await clip(clip_id)

    @api.get("/api/clips-package")
    def clips_package(ids: str = "", today: int = 0, limit: int = 20):
        """Several clips for manual posting in one zip: each video with its caption. `today=1` takes the day's best ready clips that have not been posted."""
        import tempfile
        import zipfile

        from starlette.background import BackgroundTask
        from starlette.responses import FileResponse

        limit = max(1, min(limit, 40))
        if today:
            rows = store.rows("SELECT id FROM clips WHERE status = 'ready' AND path IS NOT NULL AND created_at > ? AND NOT EXISTS (SELECT 1 FROM publications p WHERE p.clip_id = clips.id AND p.status = 'done') "
                              "ORDER BY COALESCE(json_extract(judge, '$.virality'), score * 5) DESC LIMIT ?", time.time() - 86400, limit)
            want = [r["id"] for r in rows]
        else:
            want = [int(x) for x in ids.split(",") if x.strip().isdigit()][:limit]
        tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        n = 0
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
            for cid in want:
                c = store.clip(cid)
                if not c or not c["path"] or not Path(c["path"]).exists():
                    continue
                meta = c.get("meta") or {}
                tags = " ".join(app.publisher.tags_for(c, {}))
                q = (c.get("edit") or {}).get("question")
                caption = f"{meta.get('title') or c.get('title') or ''}\n\n{meta.get('description') or ''}\n" + (f"\n{q}\n" if q else "") + f"\n{tags}\n"
                z.write(c["path"], f"clip_{cid}.mp4")
                z.writestr(f"clip_{cid}.txt", caption)
                n += 1
            z.writestr("README.txt", "Каждый клип: видео clip_N.mp4 и подпись clip_N.txt. Загружайте разные клипы на разные аккаунты, один клип не публикуйте на много аккаунтов подряд.\n")
        tmp.close()
        if not n:
            Path(tmp.name).unlink(missing_ok=True)
            raise HTTPException(404, "нет клипов с файлами для пакета")
        return FileResponse(tmp.name, media_type="application/zip", filename=f"clips_{n}.zip", background=BackgroundTask(lambda: Path(tmp.name).unlink(missing_ok=True)))

    @api.get("/api/clips/{clip_id}/package")
    def clip_package(clip_id: int):
        """Everything for a manual post (TikTok, Instagram Reels): the video plus a ready caption in one zip."""
        import io
        import zipfile

        c = get_clip(clip_id)
        if not c["path"] or not Path(c["path"]).exists():
            raise HTTPException(404, "файл клипа уже удалён")
        meta = c.get("meta") or {}
        tags = " ".join(app.cfg(c.get("project_id")).hashtags)
        caption = f"{meta.get('title') or c.get('title') or ''}\n\n{meta.get('description') or ''}\n\nСтрим: https://twitch.tv/{c['login']}\n{tags}\n"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            z.write(c["path"], f"clip_{clip_id}.mp4")
            z.writestr("caption.txt", caption)
            z.writestr("README.txt", "1) Загрузите clip_%d.mp4 в TikTok или Instagram Reels.\n2) Вставьте текст из caption.txt "
                       "(у каждого аккаунта меняйте заголовок и порядок хэштегов).\n3) Не публикуйте один клип на много аккаунтов подряд.\n" % clip_id)
        buf.seek(0)
        return StreamingResponse(buf, media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="clip_{clip_id}_package.zip"'})

    @api.post("/api/clips/batch")
    async def batch_clips(body: dict = Body()):
        """Decisions for hand-picked clips: reject, or publish to the chosen targets."""
        action, ids = body.get("action"), [int(i) for i in body.get("ids") or []][:200]
        if action not in ("reject", "publish") or not ids:
            raise HTTPException(400, "action: reject | publish, ids обязательны")
        done = skipped = 0
        for cid in ids:
            c = store.clip(cid)
            if not c:
                skipped += 1
                continue
            if action == "reject":
                store.update(cid, status="rejected")
                store.execute("DELETE FROM publications WHERE clip_id = ? AND status = 'queued'", cid)
            else:
                if not c["path"]:
                    skipped += 1
                    continue
                ids = [int(t) for t in body.get("target_ids") or []]
                if int(body.get("carousel") or 0) > 0:
                    ids += app.publisher.carousel_pick(c.get("project_id"), min(int(body["carousel"]), 20), exclude=set(ids), clip_id=cid, login=c["login"])
                for tid in ids:
                    store.add_trace(cid, "moderation", f"Отправлен на публикацию: {(store.target(tid) or {}).get('name', tid)}", "queue", target=tid)
                    store.add_publication(cid, tid)
            done += 1
        return {"done": done, "skipped": skipped}

    @api.post("/api/clips/bulk")
    async def bulk_clips(body: dict = Body()):
        """Bulk decisions on the review queue: reject clips weaker than a virality bar, or only the stale ones."""
        action = body.get("action")
        if action not in ("reject", "expire"):
            raise HTTPException(400, "action: reject | expire")
        below = float(body.get("below", 0))
        project = int(body.get("project") or 0)
        login = str(body.get("login") or "")
        flagged_only = bool(body.get("flagged_only"))
        where = ["status = 'ready'", "path IS NOT NULL",
                 "NOT EXISTS (SELECT 1 FROM publications p WHERE p.clip_id = clips.id)"]
        args: list = []
        if project:
            where.append("project_id = ?"); args.append(project)
        if login:
            where.append("login = ?"); args.append(login)
        rows = store.rows(f"SELECT id, score, judge, safety FROM clips WHERE {' AND '.join(where)} LIMIT 5000", *args)
        ids = []
        for r in rows:
            j = r.get("judge") or {}
            virality = j["virality"] if j.get("virality") is not None else min(100.0, 25 + (r["score"] or 0) * 5)
            cats = ((r.get("safety") or {}).get("categories") or {})
            flagged = any(v.get("level", 0) >= 1 for v in cats.values()) or bool((r.get("safety") or {}).get("profanity"))
            if virality < below and (flagged or not flagged_only):
                ids.append(r["id"])
        if not body.get("dry_run") and ids:
            q = ",".join("?" * len(ids))
            store.execute(f"UPDATE clips SET status = ? WHERE id IN ({q})", "rejected" if action == "reject" else "expired", *ids)
        return {"count": len(ids), "dry_run": bool(body.get("dry_run")), "of": len(rows)}

    @api.get("/api/analytics")
    def analytics_api(days: int = 14, project: int = 0):
        out = analytics.build(store, max(1, min(days, 90)), project)
        out["source"] = {"provider": app.s.stats_provider or "", "connected": bool(app.s.stats_provider and app.s.stats_api_key), "last": app.stats.last}
        return out

    @api.get("/api/stats-sync")
    async def stats_sync_status():
        """The external statistics provider: connected or not, what it follows, what it costs, when it last ran."""
        tg = [t for t in store.targets(enabled_only=True) if t["kind"] == "tiktok_bridge"]
        per_day = max(24 * 60 / max(app.s.stats_interval_min, 15), 1) * len(tg)
        return {"provider": app.s.stats_provider or "", "connected": bool(app.s.stats_provider and app.s.stats_api_key), "accounts": len(tg),
                "handles": {t["id"]: app.stats.handle(t) for t in tg}, "interval_min": app.s.stats_interval_min, "days": app.s.stats_days,
                "requests_today": app.stats.used_today(), "daily_cap": app.s.stats_daily_cap, "estimate_requests_day": round(per_day),
                "estimate_usd_month": round(per_day * 30 * 0.00188, 1), "last": app.stats.last,
                "matched": store.row("SELECT COUNT(*) AS n FROM publications WHERE post_id IS NOT NULL")["n"]}

    @api.post("/api/stats-sync/check")
    async def stats_sync_check(handle: str = Body(embed=True)):
        try:
            return {"ok": True, **await app.stats.check(handle)}
        except Exception as e:
            return {"ok": False, "message": str(e)[:300]}

    @api.post("/api/stats-sync/run")
    async def stats_sync_run():
        return await app.stats.run_once(force=True)

    @api.get("/api/scan")
    async def scan_status():
        return {"logins": app.s.scan_logins, "live": [l for l in (x.lower() for x in app.s.scan_logins) if l in app.channels], "interval_s": app.s.scan_interval_s,
                "min_score": app.s.scan_min_score, "usd_today": round(app.scan_usd[0], 2) if app.scan_usd[1] == time.strftime("%Y-%m-%d", time.gmtime()) else 0.0,
                "found_today": store.row("SELECT COUNT(*) AS n FROM clips WHERE source = 'scan' AND created_at > ?", time.time() - 86400)["n"]}

    @api.post("/api/projects/{project_id}/compilation")
    async def make_compilation(project_id: int, body: dict = Body(default={})):
        """A 'Top N moments' video from the day's best clips; it is built in the background and appears among the clips awaiting a decision."""
        if not store.project(project_id):
            raise HTTPException(404, "проект не найден")
        n, hours = max(3, min(int(body.get("n") or 5), 8)), max(2.0, min(float(body.get("hours") or 24), 72.0))
        rows = store.rows("SELECT COUNT(*) AS n FROM clips WHERE project_id = ? AND status IN ('ready', 'published') AND path IS NOT NULL AND created_at > ?", project_id, time.time() - hours * 3600)
        if rows[0]["n"] < 3:
            raise HTTPException(400, f"для подборки нужно хотя бы 3 готовых клипа за {hours:.0f} ч, сейчас {rows[0]['n']}")
        cid = store.add("compilation", time.time() - 60, time.time(), 0.0)
        store.update(cid, status="rendering", source="compilation", project_id=project_id)

        async def go():
            try:
                await compilation.build(app, project_id, n, hours, clip_id=cid)
            except Exception:
                log.warning("подборка не собралась", exc_info=True)
        asyncio.create_task(go())
        return {"clip_id": cid}

    @api.get("/api/carousel/next")
    def carousel_next(project: int = 0, login: str = ""):
        """Which account the carousel would take next for this project (shown on the publish button)."""
        ids = app.publisher.carousel_pick(project or None, 1, login=login or None)
        t = store.target(ids[0]) if ids else None
        return {"next": {"id": t["id"], "name": t["name"]} if t else None}

    @api.get("/api/digest")
    async def digest(hours: float = 24):
        return {"text": app.monitor.digest(max(1.0, min(hours, 168.0)))}

    @api.get("/api/drain")
    async def drain():
        """How many clips are being built right now: a deploy waits for zero so that a restart does not throw moments away."""
        busy = store.row("SELECT COUNT(*) AS n FROM clips WHERE status IN ('rendering', 'detected')")["n"]
        return {"busy": busy, "queue": app.queue.qsize()}

    @api.post("/api/clips/{clip_id}/label")
    async def label_clip(clip_id: int, body: dict = Body()):
        """A human verdict on any clip, rejected ones included: value 'good' | 'bad' | null, and a free comment. This is what the scoring is tuned against."""
        get_clip(clip_id)
        fields = {}
        if "value" in body:
            if body["value"] not in (None, "good", "bad"):
                raise HTTPException(400, "value: good | bad | null")
            fields["human"] = body["value"]
            store.add_trace(clip_id, "human", {"good": "Человек: момент хороший", "bad": "Человек: момент слабый", None: "Оценка человека снята"}[body["value"]], body["value"])
        if "note" in body:
            note = str(body["note"] or "").strip()[:1000] or None
            fields["human_note"] = note
            if note:
                store.add_trace(clip_id, "human", "Комментарий человека", None, note=note)
        if fields:
            store.update(clip_id, **fields)
        c = store.clip(clip_id)
        return {"ok": True, "human": c.get("human"), "note": c.get("human_note")}

    @api.get("/api/scoring-audit")
    async def scoring_audit(days: int = 7, project: int = 0):
        """How well the scoring agrees with itself and with people: where good moments are lost and how strict the judge is."""
        rows = store.rows("SELECT id, project_id, score, status, source, judge, reasons, human, error FROM clips WHERE created_at > ? AND judge IS NOT NULL "
                          + ("AND project_id = ? " if project else "") + "ORDER BY id DESC LIMIT 5000",
                          *([time.time() - days * 86400] + ([project] if project else [])))
        def would(c):
            return app.skip_reason(c["judge"], app.cfg(c["project_id"])) is None
        norm = [c for c in rows if not (c["reasons"] or {}).get("shadow")]
        shadow = [c for c in rows if (c["reasons"] or {}).get("shadow")]
        rate = lambda xs: round(100 * sum(1 for c in xs if would(c)) / len(xs), 1) if xs else None
        buckets = []
        for lo, hi in ((0, 6), (6, 8), (8, 12), (12, 20), (20, 9999)):
            xs = [c for c in rows if lo <= c["score"] < hi]
            if xs:
                buckets.append({"from": lo, "to": hi if hi < 9999 else None, "judged": len(xs), "would_pass": sum(1 for c in xs if would(c)), "pass_pct": rate(xs)})
        vir = sorted((c["judge"] or {}).get("virality") or 0 for c in rows)
        q = lambda p: vir[min(int(len(vir) * p), len(vir) - 1)] if vir else None
        labeled = [c for c in store.rows("SELECT id, project_id, judge, human, status FROM clips WHERE created_at > ? AND human IS NOT NULL "
                                         + ("AND project_id = ? " if project else ""), *([time.time() - days * 86400] + ([project] if project else [])))]
        good = [c for c in labeled if c["human"] == "good"]
        bad = [c for c in labeled if c["human"] == "bad"]
        agree = lambda xs, want: sum(1 for c in xs if c["judge"] and would(c) == want)
        out = {"days": days, "judged": len(rows), "judge_pass_pct": rate(norm), "shadow": {"n": len(shadow), "would_pass": sum(1 for c in shadow if would(c)), "pass_pct": rate(shadow)},
               "virality": {"p10": q(.1), "p50": q(.5), "p90": q(.9)}, "buckets": buckets,
               "human": {"good": len(good), "bad": len(bad), "good_judge_passed": agree(good, True), "good_judge_rejected": agree(good, False),
                         "bad_judge_passed": agree(bad, True), "bad_judge_rejected": agree(bad, False)},
               "thresholds": {"virality": app.s.auto_skip_virality, "hook": app.s.min_hook, "detector": app.s.process_min_score}}
        hints = []
        if shadow and norm and out["shadow"]["pass_pct"] is not None and out["judge_pass_pct"]:
            if len(shadow) >= 20 and out["shadow"]["pass_pct"] >= 0.6 * out["judge_pass_pct"]:
                hints.append(f"Моменты, отсеянные детектором, проходят судью почти так же часто ({out['shadow']['pass_pct']}% против {out['judge_pass_pct']}%): порог детектора отсекает много хорошего, его стоит снизить.")
            elif len(shadow) >= 20:
                hints.append(f"Порог детектора работает: отсеянные им моменты проходят судью реже ({out['shadow']['pass_pct']}% против {out['judge_pass_pct']}%).")
        elif len(shadow) < 20:
            hints.append(f"Контрольная выборка пока мала ({len(shadow)}), для выводов по порогу детектора нужно не меньше 20.")
        if len(good) >= 10 and out["human"]["good_judge_rejected"] / max(len(good), 1) > 0.3:
            hints.append(f"Судья отверг {out['human']['good_judge_rejected']} из {len(good)} моментов, которые вы отметили хорошими: он строже вас, стоит снизить порог виральности или смягчить подсказку.")
        if len(bad) >= 10 and out["human"]["bad_judge_passed"] / max(len(bad), 1) > 0.3:
            hints.append(f"Судья пропустил {out['human']['bad_judge_passed']} из {len(bad)} моментов, которые вы отметили слабыми: он мягче вас.")
        if len(good) + len(bad) < 20:
            hints.append("Отмечайте клипы «хороший» и «слабый» (в том числе отсеянные): после 20 отметок я покажу, где судья расходится с вами.")
        out["hints"] = hints
        notes = store.rows("SELECT id, login, title, status, human, human_note, judge, updated_at FROM clips WHERE human_note IS NOT NULL AND human_note != '' "
                           + ("AND project_id = ? " if project else "") + "ORDER BY updated_at DESC, id DESC LIMIT 30", *([project] if project else []))
        out["notes"] = [{"id": n["id"], "login": n["login"], "title": n["title"], "status": n["status"], "human": n["human"], "note": n["human_note"],
                         "virality": (n["judge"] or {}).get("virality") if isinstance(n["judge"], dict) else None, "hook": (n["judge"] or {}).get("hook") if isinstance(n["judge"], dict) else None} for n in notes]
        return out

    @api.post("/api/clips/{clip_id}/reject")
    async def reject(clip_id: int):
        get_clip(clip_id)
        store.update(clip_id, status="rejected")
        store.add_trace(clip_id, "moderation", "Отклонён вручную", "reject")
        store.execute("DELETE FROM publications WHERE clip_id = ? AND status = 'queued'", clip_id)
        return {"ok": True}

    @api.post("/api/clips/{clip_id}/restore")
    async def restore(clip_id: int):
        get_clip(clip_id)
        store.update(clip_id, status="ready", duplicate_of=None)
        return await clip(clip_id)

    @api.get("/media/preview/{login}.jpg")
    async def preview(login: str):
        f = app.previews / f"{login.lower()}.jpg"
        if not f.exists():
            raise HTTPException(404)
        return FileResponse(f, headers={"Cache-Control": "no-cache"})

    @api.get("/media/{clip_id}/{name}")
    async def media(clip_id: int, name: str, v: str = ""):
        c = get_clip(clip_id)
        if name == "review.mp4" and c.get("review_path"):
            f = Path(c["review_path"])
            if not f.exists():
                raise HTTPException(404)
            return FileResponse(f, headers={"Cache-Control": "no-cache"})
        if name not in ("clip.mp4", "thumb.jpg", "source.mp4", "preview.mp4") or not c["path"]:
            raise HTTPException(404)
        f = Path(c["path"]).parent / name
        if not f.exists():
            raise HTTPException(404)
        cache = "public, max-age=31536000, immutable" if v and name in ("thumb.jpg", "preview.mp4", "clip.mp4") else "no-cache"
        return FileResponse(f, headers={"Cache-Control": cache})

    # ---- live ----
    @api.post("/api/channels/{login}/clip")
    async def clip_now(login: str, seconds: float = Body(30, embed=True), project_id: int | None = Body(None, embed=True)):
        try:
            return {"clip_id": app.manual_clip(login, max(5.0, min(seconds, app.s.buffer_seconds - 10)), project_id or None)}
        except KeyError:
            raise HTTPException(404, "стрим не пишется")

    @api.get("/api/channels/{login}/chat")
    async def chat(login: str):
        ch = app.channels.get(login)
        return [[ts, m] for ts, m in list(ch.chat.messages)[-60:]] if ch else []

    # ---- publications ----
    @api.get("/api/publications")
    async def publications(target_id: int = 0, status_: str = "", limit: int = 100, before: int = 0, project: int = 0):
        where, args = ["1 = 1"], []
        if project:
            where.append("c.project_id = ?")
            args.append(project)
        if target_id:
            where.append("p.target_id = ?")
            args.append(target_id)
        if status_:
            where.append("p.status = ?")
            args.append(status_)
        if before:
            where.append("p.id < ?")
            args.append(before)
        return store.rows(
            "SELECT p.*, c.login, c.score, c.title, c.path IS NOT NULL AS has_file, t.name AS target_name, t.kind "
            f"FROM publications p JOIN clips c ON c.id = p.clip_id LEFT JOIN targets t ON t.id = p.target_id "
            f"WHERE {' AND '.join(where)} ORDER BY p.id DESC LIMIT ?", *args, min(limit, 300))

    @api.post("/api/publications/{pub_id}/retry")
    async def retry(pub_id: int):
        store.execute("UPDATE publications SET status = 'queued', error = NULL WHERE id = ? AND status = 'error'", pub_id)
        return {"ok": True}

    @api.delete("/api/publications/{pub_id}")
    async def delete_pub(pub_id: int):
        p = store.row("SELECT * FROM publications WHERE id = ?", pub_id)
        if p and p["status"] in ("queued", "error"):
            store.execute("DELETE FROM publications WHERE id = ?", pub_id)
            return {"ok": True}
        try:
            await app.publisher.delete(pub_id)
        except Exception as e:
            raise HTTPException(400, str(e)[:300])
        return {"ok": True}

    @api.get("/api/stats/experiments")
    def stats_experiments(days: int = 14, project: int = 0):
        """Account groups (hypotheses) side by side: same project, same period, mature posts with view counts."""
        now = time.time()
        rows = store.rows(
            "SELECT t.id AS tid, COALESCE(NULLIF(t.exp_group, ''), '') AS grp, p.views FROM publications p JOIN targets t ON t.id = p.target_id "
            "JOIN clips c ON c.id = p.clip_id WHERE p.status = 'done' AND p.views IS NOT NULL AND p.done_at BETWEEN ? AND ?"
            + (" AND c.project_id = ?" if project else ""), now - max(1, min(days, 90)) * 86400, now - 86400, *([project] if project else []))
        accounts = {}
        for t in store.targets(project_id=project):
            accounts.setdefault(t.get("exp_group") or "", set()).add(t["id"])
        groups: dict = {}
        for r in rows:
            groups.setdefault(r["grp"], []).append(r["views"])
        out = []
        for g, views in sorted(groups.items()):
            if not g:
                continue
            views.sort()
            out.append({"group": g, "accounts": len(accounts.get(g, ())), "posts": len(views), "avg_views": round(sum(views) / len(views)),
                        "median_views": views[len(views) // 2], "share_over_1000": round(sum(1 for v in views if v >= 1000) / len(views), 2)})
        verdict = "создайте группы: у аккаунтов в «Аккаунты → Группа эксперимента» впишите A, B …"
        if len(out) >= 2:
            ranked = sorted(out, key=lambda x: -x["avg_views"])
            top, second = ranked[0], ranked[1]
            if min(top["posts"], second["posts"]) < 15:
                verdict = "мало данных: нужно хотя бы 15 постов с цифрами в каждой группе"
            elif second["avg_views"] and top["avg_views"] >= 1.3 * second["avg_views"]:
                verdict = f"группа «{top['group']}» впереди: {top['avg_views']} против {second['avg_views']} просмотров на пост"
            else:
                verdict = "разница меньше 30%: значимого победителя пока нет"
        return {"groups": out, "verdict": verdict}

    @api.get("/api/stats/insights")
    def stats_insights(days: int = 30, project: int = 0):
        """What actually works: views by headline variant and by posting hour (Moscow time)."""
        since = time.time() - max(1, min(days, 90)) * 86400
        rows = store.rows("SELECT p.variant, p.done_at, p.views FROM publications p JOIN clips c ON c.id = p.clip_id "
                          "WHERE p.status = 'done' AND p.views IS NOT NULL AND p.done_at > ?" + (" AND c.project_id = ?" if project else ""),
                          since, *([project] if project else []))
        variants: dict = {}
        hours: dict = {}
        for r in rows:
            v = variants.setdefault(r["variant"] or 0, [0, 0])
            v[0] += 1
            v[1] += r["views"]
            h = hours.setdefault((time.gmtime((r["done_at"] or 0) + 3 * 3600).tm_hour), [0, 0])
            h[0] += 1
            h[1] += r["views"]
        avg = lambda d: [{"key": k, "posts": n, "avg_views": round(v / n)} for k, (n, v) in sorted(d.items())]
        return {"variants": avg(variants), "hours": avg(hours), "samples": len(rows)}

    @api.get("/api/stats")
    def stats(days: int = 7, project: int = 0):
        since = time.time() - max(1, min(days, 90)) * 86400
        pw, pa = (" AND project_id = ?", [project]) if project else ("", [])
        by_streamer = store.rows(
            "SELECT login, COUNT(*) AS clips, COALESCE(SUM(status = 'published'), 0) AS published, "
            "COALESCE(SUM(status = 'rejected'), 0) AS rejected, COALESCE(SUM(status = 'expired'), 0) AS expired, "
            "COALESCE(SUM(status = 'error'), 0) AS errors, ROUND(AVG(score), 1) AS avg_score "
            f"FROM clips WHERE created_at > ?{pw} GROUP BY login ORDER BY clips DESC", since, *pa)
        views = {r["login"]: r["views"] for r in store.rows(
            "SELECT c.login, COALESCE(SUM(p.views), 0) AS views FROM publications p JOIN clips c ON c.id = p.clip_id "
            f"WHERE p.status = 'done' AND p.done_at > ?{pw.replace('project_id', 'c.project_id')} GROUP BY c.login", since, *pa)}
        for r in by_streamer:
            r["views"] = views.get(r["login"], 0)
        by_target = store.rows(
            "SELECT t.id, t.name, t.kind, COUNT(*) AS posts, COALESCE(SUM(p.views), 0) AS views, "
            "COALESCE(SUM(p.status = 'error'), 0) AS errors FROM publications p JOIN targets t ON t.id = p.target_id "
            "JOIN clips c ON c.id = p.clip_id WHERE p.created_at > ?" + pw.replace("project_id", "c.project_id") +
            " GROUP BY t.id ORDER BY posts DESC", since, *pa)
        top = store.rows(
            "SELECT p.id, p.url, p.views, c.id AS clip_id, c.login, c.title, t.kind FROM publications p "
            "JOIN clips c ON c.id = p.clip_id JOIN targets t ON t.id = p.target_id WHERE p.status = 'done' AND p.done_at > ?"
            + pw.replace("project_id", "c.project_id") + " AND p.views IS NOT NULL ORDER BY p.views DESC LIMIT 10", since, *pa)
        totals = store.row(
            "SELECT COUNT(*) AS clips, COALESCE(SUM(status = 'published'), 0) AS published, "
            "COALESCE(SUM(status = 'rejected'), 0) AS rejected, COALESCE(SUM(status = 'expired'), 0) AS expired "
            f"FROM clips WHERE created_at > ?{pw}", since, *pa)
        return {"days": days, "totals": totals, "by_streamer": by_streamer, "by_target": by_target, "top": top}

    # ---- projects ----
    def project_out(p: dict) -> dict:
        now = time.time()
        return {**p, "auto_discover": bool(p["auto_discover"]), "profile": profiles.normalize(p.get("profile")),
                "overrides": profiles.clean_overrides(p.get("overrides"), LAYOUTS),
                "streamers": store.row("SELECT COUNT(*) AS n FROM streamer_projects WHERE project_id = ?", p["id"])["n"],
                "targets": store.row("SELECT COUNT(*) AS n FROM targets WHERE project_id = ?", p["id"])["n"],
                "modes": {m: store.row("SELECT COUNT(*) AS n FROM targets WHERE project_id = ? AND mode = ?", p["id"], m)["n"] for m in ("manual", "auto")},
                "clips_24h": store.row("SELECT COUNT(*) AS n FROM clips WHERE project_id = ? AND created_at > ?",
                                       p["id"], now - 86400)["n"],
                "live": sum(1 for ch in app.channels.values() if p["id"] in ch.project_ids)}

    def project_fields(body: dict) -> dict:
        out = {}
        if "name" in body:
            name = str(body["name"]).strip()
            if not name:
                raise HTTPException(400, "укажите название проекта")
            out["name"] = name[:60]
        if "game_name" in body:
            out["game_name"] = str(body["game_name"]).strip()
        if "language" in body:
            out["language"] = str(body["language"]).strip().upper()[:5] or "RU"
        for k, lo, hi in (("min_viewers", 0, 1_000_000), ("max_streams", 1, 50)):
            if k in body:
                out[k] = max(lo, min(int(body[k]), hi))
        if "auto_discover" in body:
            out["auto_discover"] = int(bool(body["auto_discover"]))
        if "client_name" in body:
            out["client_name"] = str(body["client_name"] or "").strip()[:80]
        if "goal_views_day" in body:
            out["goal_views_day"] = max(0, int(body["goal_views_day"] or 0)) or None
        if "fixed_cost_month" in body:
            out["fixed_cost_month"] = max(0.0, float(body["fixed_cost_month"] or 0)) or None
        if "ai_budget_day" in body:
            out["ai_budget_day"] = max(0.0, float(body["ai_budget_day"] or 0)) or None
        if "profile" in body:
            out["profile"] = profiles.normalize(body["profile"])
        if "overrides" in body:
            out["overrides"] = profiles.clean_overrides(body["overrides"], LAYOUTS)
        return out

    def client_report(pid: int, days: int) -> dict:
        """What the client may see: reach only. No account names, costs or settings."""
        days = max(1, min(days, 90))
        now = time.time()
        p = store.project(pid)
        rows = store.rows(
            "SELECT p.id, p.views, p.done_at, p.url, t.kind, c.title FROM publications p JOIN targets t ON t.id = p.target_id "
            "JOIN clips c ON c.id = p.clip_id WHERE p.status = 'done' AND COALESCE(c.project_id, ?) = ? AND p.done_at > ?",
            app.default_project_id, pid, now - 2 * days * 86400)
        cur = [r for r in rows if r["done_at"] > now - days * 86400]
        prev = [r for r in rows if r["done_at"] <= now - days * 86400]
        views = lambda xs: sum(r["views"] or 0 for r in xs)
        with_views = [r for r in cur if r["views"] is not None]
        daily: dict = {}
        for r in cur:
            d = time.strftime("%d.%m", time.gmtime(r["done_at"] + 3 * 3600))
            row = daily.setdefault(d, {"day": d, "posts": 0, "views": 0})
            row["posts"] += 1
            row["views"] += r["views"] or 0
        by_kind: dict = {}
        for r in cur:
            row = by_kind.setdefault(KIND_LABELS.get(r["kind"], r["kind"]), {"platform": KIND_LABELS.get(r["kind"], r["kind"]), "posts": 0, "views": 0})
            row["posts"] += 1
            row["views"] += r["views"] or 0
        top = sorted((r for r in with_views if r["views"]), key=lambda r: -r["views"])[:10]
        return {"project": p["name"], "client": p.get("client_name") or "", "days": days, "posts": len(cur), "posts_with_views": len(with_views),
                "views": views(cur), "avg_views": round(views(with_views) / len(with_views)) if with_views else None,
                "prev_views": views(prev), "prev_posts": len(prev), "daily": list(daily.values())[::-1], "platforms": list(by_kind.values()),
                "top": [{"title": r["title"] or "", "views": r["views"], "url": r["url"], "platform": KIND_LABELS.get(r["kind"], r["kind"]),
                         "date": time.strftime("%d.%m", time.gmtime(r["done_at"] + 3 * 3600))} for r in top]}

    @api.post("/api/projects/{project_id}/report-link")
    async def report_link(project_id: int, body: dict = Body(default={})):
        """Public read-only link for the client; making a new one revokes the old."""
        import secrets
        if not store.project(project_id):
            raise HTTPException(404, "проект не найден")
        token = None if body.get("revoke") else secrets.token_urlsafe(24)
        store.update_project(project_id, report_token=token)
        return {"token": token}

    @api.get("/r/{token}")
    async def public_report(token: str, days: int = 7):
        from html import escape
        p = store.row("SELECT id FROM projects WHERE report_token = ? AND report_token IS NOT NULL", token)
        if not p:
            raise HTTPException(404)
        r = client_report(p["id"], days)
        fmt = lambda n: "—" if n is None else f"{n:,}".replace(",", " ")
        delta = ""
        if r["prev_views"]:
            pct = round((r["views"] - r["prev_views"]) / r["prev_views"] * 100)
            delta = f'<span class="{"up" if pct >= 0 else "down"}">{"+" if pct >= 0 else ""}{pct}% к предыдущему периоду</span>'
        mx = max((d["views"] for d in r["daily"]), default=0) or 1
        bars = "".join(f'<div class="bar" title="{d["day"]}: {fmt(d["views"])}"><i style="height:{max(4, round(d["views"] / mx * 100))}%"></i><b>{d["day"]}</b></div>' for d in r["daily"])
        plats = "".join(f'<tr><td>{escape(x["platform"])}</td><td>{x["posts"]}</td><td>{fmt(x["views"])}</td></tr>' for x in r["platforms"])
        link = lambda x: f'<a href="{escape(x["url"])}">открыть</a>' if (x["url"] or "").startswith("http") else ""
        tops = "".join(f'<tr><td>{escape(x["date"])}</td><td>{escape(x["platform"])}</td><td>{escape(x["title"])}</td><td>{fmt(x["views"])}</td><td>{link(x)}</td></tr>' for x in r["top"])
        links = "".join(f'<a href="?days={d}"{" class=on" if d == r["days"] else ""}>{l}</a>' for d, l in ((1, "сутки"), (7, "7 дней"), (30, "30 дней")))
        note = '<p class="note">За выбранный период публикаций ещё нет.</p>' if not r["posts"] else "" if r["posts_with_views"] == r["posts"] else f'<p class="note">По {r["posts"] - r["posts_with_views"]} из {r["posts"]} постов цифры просмотров ещё не получены, итог может вырасти.</p>'
        page = f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>Отчёт: {escape(r["project"])}</title><style>
body{{font:15px/1.5 system-ui,sans-serif;background:#0b0c10;color:#e8e8ea;margin:0;padding:32px 16px}}main{{max-width:900px;margin:auto}}
h1{{font-size:24px;margin:0 0 4px}}h2{{font-size:16px;margin:28px 0 8px;color:#9a9aa5}}.sub{{color:#9a9aa5}}.tabs a{{color:#9a9aa5;margin-right:14px;text-decoration:none}}.tabs a.on{{color:#fff;border-bottom:2px solid #ff3d8b}}
.kpi{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-top:18px}}.kpi div{{background:#14151b;border:1px solid #23242c;border-radius:12px;padding:14px}}
.kpi b{{display:block;font-size:26px}}.kpi span{{color:#9a9aa5;font-size:13px}}.up{{color:#4ade80}}.down{{color:#f87171}}
.bars{{display:flex;gap:4px;align-items:flex-end;height:120px;margin-top:8px}}.bar{{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%}}.bar i{{display:block;width:100%;background:#ff3d8b99;border-radius:3px}}.bar b{{font-size:10px;color:#9a9aa5;font-weight:400;margin-top:4px}}
table{{width:100%;border-collapse:collapse}}td,th{{text-align:left;padding:8px 6px;border-top:1px solid #23242c;font-size:14px}}th{{color:#9a9aa5;font-weight:400}}a{{color:#ff3d8b}}.note{{color:#fbbf24;font-size:13px}}
</style><main><h1>{escape(r["client"] or r["project"])}</h1><div class="sub">Проект «{escape(r["project"])}» · охваты за период</div>
<p class="tabs">{links}</p>
<div class="kpi"><div><b>{fmt(r["views"])}</b><span>просмотров</span><br>{delta}</div><div><b>{r["posts"]}</b><span>публикаций</span></div><div><b>{fmt(r["avg_views"])}</b><span>просмотров на пост</span></div></div>{note}
<h2>По дням</h2><div class="bars">{bars}</div><h2>По площадкам</h2><table><tr><th>Площадка</th><th>Постов</th><th>Просмотров</th></tr>{plats}</table>
<h2>Лучшие публикации</h2><table><tr><th>Дата</th><th>Площадка</th><th>Заголовок</th><th>Просмотры</th><th></th></tr>{tops}</table></main></html>"""
        return HTMLResponse(page, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})

    @api.get("/api/projects/{project_id}/client-report")
    async def client_report_json(project_id: int, days: int = 7):
        if not store.project(project_id):
            raise HTTPException(404, "проект не найден")
        return client_report(project_id, days)

    @api.post("/api/projects/{project_id}/publish-mode")
    async def project_publish_mode(project_id: int, body: dict = Body()):
        """One switch for the whole project: every account either waits for approval or posts strong clips by itself."""
        mode = body.get("mode")
        if mode not in ("manual", "auto"):
            raise HTTPException(400, "режим: manual | auto")
        if not store.project(project_id):
            raise HTTPException(404, "проект не найден")
        n = 0
        for t in store.targets(project_id=project_id):
            if t["mode"] != mode:
                store.update_target(t["id"], mode=mode)
                n += 1
        app.publisher._plan_cache = {}
        return {"changed": n, "mode": mode}

    @api.get("/api/projects/check-category")
    async def check_category(game: str, language: str = "RU"):
        """Is this the exact Twitch category name? Shows who is live there right now (what auto-discovery would see)."""
        game = game.strip()
        if not game:
            raise HTTPException(400, "укажите название категории")
        try:
            streams = await category_streams(app.http, game, (language or "RU").upper()[:5], 20)
        except Exception as e:
            raise HTTPException(502, f"Twitch не ответил: {str(e)[:120]}")
        return {"found": bool(streams), "game": streams[0].game if streams else None, "count": len(streams),
                "streams": [{"login": x.login, "name": x.display_name, "viewers": x.viewers, "title": x.title} for x in streams[:8]]}

    @api.get("/api/projects/report")
    def projects_report(days: int = 7, project: int = 0):
        """Goal against fact per project: views, growth over 24 h, posts, AI spend and the price of 1000 views."""
        days = max(1, min(days, 90))
        now = time.time()
        since = now - days * 86400
        rate = app.s.usd_rub
        out = []
        for p in store.projects():
            if project and p["id"] != project:
                continue
            pid, dflt = p["id"], app.default_project_id
            c = store.row("SELECT COUNT(*) AS clips, COALESCE(SUM(status = 'ready'), 0) AS ready, COALESCE(SUM(status = 'published'), 0) AS published "
                          "FROM clips WHERE COALESCE(project_id, ?) = ? AND created_at > ?", dflt, pid, since)
            posts = store.rows(
                "SELECT p.id, p.views, p.done_at, "
                "(SELECT views FROM pub_stats s WHERE s.pub_id = p.id ORDER BY ts DESC LIMIT 1) AS cur, "
                "COALESCE((SELECT views FROM pub_stats s WHERE s.pub_id = p.id AND ts <= ? ORDER BY ts DESC LIMIT 1), 0) AS base "
                "FROM publications p JOIN clips c ON c.id = p.clip_id "
                "WHERE p.status = 'done' AND COALESCE(c.project_id, ?) = ? AND p.done_at > ?", now - 86400, dflt, pid, since)
            with_views = [x for x in posts if x["views"] is not None]
            views = sum(x["views"] for x in with_views)
            gain = sum(max((x["cur"] if x["cur"] is not None else x["views"]) - x["base"], 0) for x in with_views)
            usd = store.row("SELECT COALESCE(SUM(%s), 0) AS usd FROM clips WHERE COALESCE(project_id, ?) = ? AND created_at > ?" % COST_SQL,
                            dflt, pid, since)["usd"]
            fixed = (p.get("fixed_cost_month") or 0) * days / 30
            total = usd * rate + fixed
            daily: dict = {}
            for x in posts:
                d = time.strftime("%m-%d", time.gmtime((x["done_at"] or 0) + 3 * 3600))
                row = daily.setdefault(d, {"day": d, "posts": 0, "views": 0})
                row["posts"] += 1
                row["views"] += x["views"] or 0
            goal = p.get("goal_views_day")
            out.append({"id": pid, "name": p["name"], "days": days, "goal_views_day": goal, "ai_budget_day": p.get("ai_budget_day"),
                        **c, "posts": len(posts), "posts_with_views": len(with_views), "views": views,
                        "avg_views": round(views / len(with_views)) if with_views else None, "gain_24h": gain,
                        "goal_pct": round(gain / goal * 100) if goal else None,
                        "ai_usd": round(usd, 3), "ai_rub": round(usd * rate), "fixed_rub": round(fixed), "total_rub": round(total),
                        "fixed_cost_month": p.get("fixed_cost_month"), "ai_day_usd": round(app.ai_spent_day(pid), 3),
                        "cost_per_1000_rub": round(total / (views / 1000), 1) if views else None,
                        "daily": sorted(daily.values(), key=lambda r: r["day"])})
        return {"days": days, "usd_rub": rate, "projects": out}

    @api.get("/api/project-presets")
    async def project_presets():
        return {"presets": {k: {"label": v["label"], "moments": v["moments"], "titles": v["titles"]} for k, v in profiles.PRESETS.items()},
                "defaults": {k: getattr(app.s, k) for k in (*profiles.OVERRIDES, "hashtags", "layout")}}

    @api.get("/api/projects")
    async def projects(request: Request):
        owner = request.state.user["role"] == "owner"
        return [{k: v for k, v in project_out(p).items() if owner or k != "report_token"} for p in store.projects()]

    @api.post("/api/projects")
    async def add_project(body: dict = Body()):
        fields = project_fields(body)
        if not fields.get("name"):
            raise HTTPException(400, "укажите название проекта")
        pid = store.add_project(**{"game_name": "", "language": "RU", "min_viewers": 5000, "max_streams": 8,
                                   "auto_discover": int(bool(fields.get("game_name"))), **fields})
        app.discovery_kick.set()
        return project_out(store.project(pid))

    @api.put("/api/projects/{project_id}")
    async def put_project(project_id: int, body: dict = Body()):
        if not store.project(project_id):
            raise HTTPException(404, "проект не найден")
        store.update_project(project_id, **project_fields(body))
        app._cfg.clear()
        app._spent.clear()
        app.discovery_kick.set()
        return project_out(store.project(project_id))

    @api.delete("/api/projects/{project_id}")
    async def delete_project(project_id: int):
        old = store.project(project_id)
        if not old:
            raise HTTPException(404, "проект не найден")
        p = project_out(old)
        if p["streamers"] or p["targets"]:
            raise HTTPException(400, "в проекте есть стримеры или площадки: перенесите или удалите их")
        if len(store.projects()) == 1:
            raise HTTPException(400, "нельзя удалить последний проект")
        store.delete_project(project_id)
        return {"ok": True}

    # ---- streamers ----
    @api.get("/api/streamers")
    def streamers(project: int = 0):
        live = {login: ch for login, ch in app.channels.items() if not project or project in ch.project_ids}
        names = {pr["id"]: pr["name"] for pr in store.projects()}
        member = store.memberships()
        out = []
        for p in store.streamers(project_id=project):
            ch = live.get(p["login"])
            out.append({**p, "projects": [{"id": pid, "name": names.get(pid, "?"), "list": lst} for pid, lst in sorted(member.get(p["login"], {}).items())],
                        "live": bool(ch), "viewers": ch.stream.viewers if ch else None,
                        "title": ch.stream.title if ch else None,
                        "has_preview": (app.previews / f"{p['login']}.jpg").exists()})
        known = {p["login"] for p in out}
        for login, ch in live.items():
            if login not in known:
                out.append({"login": login, "display_name": ch.stream.display_name, "avatar": ch.stream.avatar,
                            "list": "auto", "layout": "", "facecam": None, "sensitivity": 1.0, "hashtags": [],
                            "projects": [{"id": pid, "name": names.get(pid, "?"), "list": "auto"} for pid in ch.project_ids],
                            "live": True, "viewers": ch.stream.viewers, "title": ch.stream.title,
                            "has_preview": (app.previews / f"{login}.jpg").exists()})
        stats = {r["login"]: r for r in store.rows(
            "SELECT login, COUNT(*) AS clips, COALESCE(SUM(status = 'published'), 0) AS published, ROUND(AVG(score), 1) AS avg_score "
            "FROM clips WHERE created_at > ? GROUP BY login", time.time() - 86400)}
        for s in out:
            s["stats"] = stats.get(s["login"], {"clips": 0, "published": 0, "avg_score": None})
        return out

    @api.put("/api/streamers/{login}")
    async def put_streamer(login: str, body: dict = Body()):
        login = login.lower().strip()
        fields = {}
        if "list" in body:
            if body["list"] not in ("white", "black", "auto"):
                raise HTTPException(400, "list: white | black | auto")
            fields["list"] = body["list"]
        if "layout" in body:
            if body["layout"] not in ("", *LAYOUTS):
                raise HTTPException(400, "неизвестная раскладка")
            fields["layout"] = body["layout"]
        if "facecam" in body:
            fc = body["facecam"]
            if fc is not None and (len(fc) != 4 or not all(0 <= float(v) <= 1 for v in fc)):
                raise HTTPException(400, "facecam: [x, y, w, h] в долях кадра")
            fields["facecam"] = [round(float(v), 4) for v in fc] if fc else None
            fields["facecam_auto"] = 0   # a person marked it: the automatic search never overwrites it
        if "project_id" in body:
            if not store.project(int(body["project_id"])):
                raise HTTPException(400, "проект не найден")
            fields["project_id"] = int(body["project_id"])
        sets = None
        if "projects" in body:
            sets = []
            for item in body["projects"]:
                if not store.project(int(item["id"])) or item.get("list", "white") not in ("white", "black"):
                    raise HTTPException(400, "projects: [{id, list: white | black}] для существующих проектов")
                sets.append((int(item["id"]), item.get("list", "white")))
            if not sets:
                raise HTTPException(400, "стример должен участвовать хотя бы в одном проекте (или удалите его)")
        if "sensitivity" in body:
            fields["sensitivity"] = max(0.3, min(float(body["sensitivity"]), 3.0))
        if "hashtags" in body:
            fields["hashtags"] = [("#" + t.lstrip("#")).strip() for t in body["hashtags"] if t.strip("# ")]
        ch = app.channels.get(login)
        if ch and not store.streamer(login):
            fields.update(display_name=ch.stream.display_name, avatar=ch.stream.avatar)
        if not store.streamer(login):
            fields.setdefault("project_id", (ch.project_id if ch else None) or app.default_project_id)
        store.upsert_streamer(login, **fields)
        if sets:
            store.set_memberships(login, sets)
        app.reload_profiles()
        return {**store.streamer(login), "projects": [{"id": pid, "list": lst} for pid, lst in sorted(store.memberships().get(login, {}).items())]}

    @api.post("/api/streamers/{login}/facecam/auto")
    async def facecam_auto(login: str):
        """Suggest the webcam rectangle from the current live frame; the owner confirms it on the picker."""
        from .facecam import detect_facecam

        frame = app.previews / f"{login.lower()}.jpg"
        if not frame.exists():
            raise HTTPException(404, "нет кадра: стример сейчас не в эфире")
        rect = await asyncio.to_thread(detect_facecam, frame)
        return {"facecam": rect, "message": None if rect else "Вебку не нашёл: отметьте её мышкой"}

    @api.delete("/api/streamers/{login}")
    async def delete_streamer(login: str, project: int = 0):
        """With ?project=ID the streamer only leaves that project (and disappears with the last one); without it, all projects."""
        if project:
            store.remove_membership(login.lower(), project)
        else:
            store.delete_streamer(login.lower())
        app.reload_profiles()
        return {"ok": True}

    # ---- settings ----
    def settings_out(hide: bool) -> dict:
        return {k: ("••••" if hide and k in SECRET_FIELDS and getattr(app.s, k) else mask(k, getattr(app.s, k))) for k in EDITABLE}

    @api.get("/api/settings")
    async def get_settings(request: Request):
        return settings_out(request.state.user["role"] != "owner")

    @api.put("/api/settings")
    async def put_settings(values: dict = Body()):
        current = {k: getattr(app.s, k) for k in EDITABLE}
        try:
            app.apply_settings(unmask(values, current))
        except Exception as e:
            raise HTTPException(400, f"неверное значение: {e}")
        return settings_out(False)

    # ---- targets ----
    def target_out(t: dict, hide: bool = False) -> dict:
        return {**t, "config": {k: ("••••" if hide and v else mask(k, v)) for k, v in (t["config"] or {}).items()}, "policy": policy.normalize(t.get("policy")),
                "default_caption": CAPTIONS[t["kind"]], "plan": app.publisher.plan(t)}

    @api.get("/api/targets")
    def targets(request: Request, project: int = 0):
        hide = request.state.user["role"] != "owner"
        return {"fields": FIELDS, "captions": CAPTIONS, "targets": [target_out(t, hide) for t in store.targets(project_id=project)],
                "policy": {"categories": policy.CATEGORIES, "themes": policy.THEMES, "presets": policy.PRESETS}}

    def target_fields(body: dict, old: dict | None = None) -> dict:
        out = {k: body[k] for k in ("name", "mode", "daily_limit", "min_score", "min_interval_min", "caption",
                                    "quiet_from", "quiet_to", "niche") if k in body}
        if "policy" in body:
            out["policy"] = policy.normalize(body["policy"])
        if "enabled" in body:
            out["enabled"] = int(bool(body["enabled"]))
        if "config" in body:
            kind = body.get("kind") or old["kind"]
            cfg = {k: (str(body["config"].get(k)).strip() if body["config"].get(k) not in (None, "") else None)
                   for k in FIELDS[kind]}
            new_cfg = unmask(cfg, (old or {}).get("config") or {})
            out["config"] = new_cfg
            if old and new_cfg != old["config"]:
                out.update(check_ok=None, check_message=None)
        if out.get("mode") not in (None, "auto", "manual"):
            raise HTTPException(400, "mode: auto | manual")
        return out

    @api.post("/api/targets")
    async def add_target(body: dict = Body()):
        if body.get("kind") not in FIELDS:
            raise HTTPException(400, "kind: telegram | vk | youtube | tiktok_bridge")
        fields = target_fields(body)
        fields.setdefault("name", body["kind"])
        pid = int(body.get("project_id") or app.default_project_id)
        if not store.project(pid):
            raise HTTPException(400, "проект не найден")
        tid = store.add_target(kind=body["kind"], **{**fields, "enabled": 0, "project_id": pid})
        return target_out(store.target(tid))

    async def run_check(t: dict) -> dict:
        missing = [k for k in FIELDS[t["kind"]] if k != "privacy" and not (t["config"] or {}).get(k)]
        if missing:
            res = {"ok": False, "message": "не заполнено: " + ", ".join(missing)}
        else:
            try:
                msg = await CHECKS[t["kind"]](app.http, t["config"])
                if t["kind"] == "tiktok_bridge":
                    known = (kv_get("_bridge_state") or {}).get("accounts") or []
                    ids = {str(a.get("id")): a for a in known}
                    acc_id = str(t["config"].get("account_id", "")).strip()
                    if known and acc_id not in ids:
                        by_name = [a for a in known if str(a.get("name")) == acc_id]
                        hint = f" Это имя аккаунта, нужен его ID: {by_name[0]['id']}." if by_name else ""
                        raise RuntimeError(f"ID {acc_id!r} нет среди аккаунтов DeadSouls.{hint} Возьмите ID из карточки «Аккаунты DeadSouls» "
                                           "или нажмите «Добавить все как площадки».")
                    if known:
                        a = ids[acc_id]
                        msg = f"аккаунт {a.get('name') or acc_id} найден в DeadSouls, статус: {a.get('status') or 'не указан'}"
                res = {"ok": True, "message": msg}
            except Exception as e:
                res = {"ok": False, "message": str(e)[:300]}
        store.update_target(t["id"], check_ok=int(res["ok"]), check_message=res["message"], checked_at=time.time())
        return res

    @api.put("/api/targets/{target_id}")
    async def put_target(target_id: int, body: dict = Body()):
        old = store.target(target_id)
        if not old:
            raise HTTPException(404)
        fields = target_fields(body, old)
        enable = fields.pop("enabled", None)
        store.update_target(target_id, **fields)
        if enable:
            t = store.target(target_id)
            if not t["check_ok"]:
                res = await run_check(t)
                if not res["ok"]:
                    raise HTTPException(400, f"площадка не включена: {res['message']}")
        if enable is not None:
            store.update_target(target_id, enabled=enable)
        return target_out(store.target(target_id))

    @api.delete("/api/targets/{target_id}")
    async def delete_target(target_id: int):
        store.delete_target(target_id)
        return {"ok": True}

    @api.post("/api/targets/{target_id}/check")
    async def check_target(target_id: int):
        t = store.target(target_id)
        if not t:
            raise HTTPException(404)
        return await run_check(t)

    @api.post("/api/targets/{target_id}/test")
    async def test_target(target_id: int):
        t = store.target(target_id)
        if not t:
            raise HTTPException(404)
        res = await run_check(t)
        if not res["ok"]:
            return res
        try:
            return {"ok": True, "message": await TESTS[t["kind"]](app.http, t["config"])}
        except Exception as e:
            return {"ok": False, "message": str(e)[:300]}

    # ---- brain ----
    @api.get("/api/brain")
    def brain(hours: float = 24):
        hit = brain_cache.get(hours)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
        out = clean_nan(brain_compute(hours))
        brain_cache[hours] = (time.time(), out)
        return out

    def brain_compute(hours: float):
        m = app.brain.metrics(hours)
        recent = store.rows(
            "SELECT v.slug, v.login, v.title, v.created, v.duration, v.views, v.clip_id, c.source, c.score, "
            "EXISTS (SELECT 1 FROM clips x WHERE x.login = v.login AND x.moment_start BETWEEN v.created - 900 AND v.created + 900) AS covered "
            "FROM viewer_clips v LEFT JOIN clips c ON c.id = v.clip_id WHERE v.created > ? ORDER BY v.views DESC LIMIT 60",
            time.time() - hours * 3600)
        r = app.brain.ranker
        model = {"active": bool(r.model), "meta": r.meta, "last_train": app.brain.last_train or store.get_settings().get("_last_train")}
        sources = store.rows("SELECT COALESCE(source, 'detector') AS source, COUNT(*) AS n, ROUND(AVG(score), 1) AS avg, "
                             "COALESCE(SUM(status = 'published'), 0) AS published FROM clips WHERE created_at > ? GROUP BY 1",
                             time.time() - hours * 3600)
        judged = store.rows("SELECT id, login, score, judge, safety, source, created_at FROM clips WHERE judge IS NOT NULL "
                            "ORDER BY id DESC LIMIT 30")
        return {**m, "model": model, "sources": sources, "judged": judged, "viewer_clips": recent, "features": store.row(
            "SELECT COUNT(*) AS n, COUNT(DISTINCT login) AS channels FROM features")}

    # ---- health / alerts / log ----
    @api.get("/api/health")
    def health():
        return app.monitor.health()

    @api.post("/api/alerts/link")
    async def link_alerts():
        try:
            return await app.monitor.start_link()
        except Exception as e:
            raise HTTPException(400, str(e)[:300])

    @api.post("/api/alerts/test")
    async def test_alert():
        if not app.s.alerts_chat_id:
            raise HTTPException(400, "алерты не привязаны")
        await app.monitor._send("Тестовый алерт: всё работает.")
        return {"ok": True}

    @api.get("/api/log")
    async def logs(level: str = "INFO", limit: int = 400, q: str = ""):
        levels = {"INFO": 20, "WARNING": 30, "ERROR": 40}
        rows = [r for r in app.logs.records if levels.get(r["level"], 20) >= levels.get(level, 20)
                and (not q or q.lower() in r["msg"].lower())]
        return rows[-limit:][::-1]

    dist = STATIC / "dist"
    if (dist / "assets").exists():
        api.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @api.get("/{path:path}")
    async def spa(path: str):
        index = dist / "index.html" if (dist / "index.html").exists() else STATIC / "index.html"
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return api
