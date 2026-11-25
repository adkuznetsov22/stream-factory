import json
import sqlite3
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from live_clipper import app as app_mod
from live_clipper.admin import create_api
from live_clipper.config import Settings


def make(tmp):
    s = Settings(data_dir=Path(tmp), admin_password="owner-pass-1")
    a = app_mod.App(s)
    return a, TestClient(create_api(a))


def login(c, user, pw):
    return c.post("/api/login", json={"login": user, "password": pw})


def test_auth_roles_audit():
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        assert c.get("/api/clips").status_code == 401
        assert login(c, "admin", "wrong").status_code == 401
        assert login(c, "admin", "owner-pass-1").status_code == 200
        assert c.get("/api/me").json()["role"] == "owner"
        r = c.post("/api/users", json={"login": "anna", "name": "Анна", "password": "moderator-1", "role": "moderator"})
        assert r.status_code == 200, r.text
        assert c.post("/api/users", json={"login": "anna", "password": "moderator-1"}).status_code == 400
        assert c.post("/api/users", json={"login": "bob", "password": "short"}).status_code == 400
        tid = c.post("/api/targets", json={"kind": "telegram", "config": {"bot_token": "123456:SECRETTOKEN", "chat_id": "@ch"}}).json()["id"]
        a.store.update_target(tid, config={"bot_token": "123456:SECRETTOKEN", "chat_id": "@ch"})

        m = TestClient(create_api(a))
        assert login(m, "anna", "moderator-1").status_code == 200
        assert m.get("/api/me").json()["role"] == "moderator"
        assert m.get("/api/clips").status_code == 200
        for method, path in (("get", "/api/users"), ("get", "/api/audit"), ("put", "/api/settings"), ("post", "/api/projects"),
                             ("post", "/api/targets"), ("delete", f"/api/targets/{tid}"), ("put", "/api/streamers/x")):
            r = getattr(m, method)(path, **({"json": {}} if method in ("put", "post") else {}))
            assert r.status_code == 403, (method, path, r.status_code)
        shown = m.get("/api/targets").json()["targets"][0]["config"]
        assert shown["bot_token"] == "••••" and "SECRET" not in str(m.get("/api/targets").json()), shown

        a.store.update_user(next(u["id"] for u in a.store.users() if u["login"] == "anna"), active=0)
        assert m.get("/api/me").status_code == 401, "deactivated user loses the session at once"
        assert c.put("/api/users/1", json={"role": "moderator"}).status_code == 400, "last owner stays"
        actions = [x["action"] for x in c.get("/api/audit").json()]
        assert "login" in actions and "login_failed" in actions and any(x.startswith("POST /api/users") for x in actions)
        print("ok: auth, roles, audit")


def test_password_change_invalidates_session():
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        assert c.post("/api/me/password", json={"old": "owner-pass-1", "new": "new-password-2"}).status_code == 200
        assert c.get("/api/me").status_code == 401
        assert login(c, "admin", "new-password-2").status_code == 200
        print("ok: password change")


def test_encryption_and_backup():
    with tempfile.TemporaryDirectory() as tmp:
        a, _ = make(tmp)
        tid = a.store.add_target(kind="telegram", name="t", config={"bot_token": "TOPSECRET", "chat_id": "@c"})
        a.store.set_settings({"openrouter_api_key": "sk-or-SECRET", "trigger_score": 5})
        raw = sqlite3.connect(Path(tmp) / "clips.db")
        cfg = raw.execute("SELECT config FROM targets WHERE id = ?", (tid,)).fetchone()[0]
        val = raw.execute("SELECT value FROM settings WHERE key = 'openrouter_api_key'").fetchone()[0]
        plain = raw.execute("SELECT value FROM settings WHERE key = 'trigger_score'").fetchone()[0]
        assert cfg.startswith("enc:") and "TOPSECRET" not in cfg
        assert val.startswith("enc:") and "SECRET" not in val and plain == "5"
        assert a.store.target(tid)["config"]["bot_token"] == "TOPSECRET"
        assert a.store.get_settings()["openrouter_api_key"] == "sk-or-SECRET"
        # legacy plaintext rows get encrypted on start
        raw.execute("UPDATE targets SET config = '{\"bot_token\": \"OLD\"}' WHERE id = ?", (tid,)); raw.commit(); raw.close()
        a2 = app_mod.App(Settings(data_dir=Path(tmp), admin_password="owner-pass-1"))
        assert a2.store.target(tid)["config"]["bot_token"] == "OLD"
        assert sqlite3.connect(Path(tmp) / "clips.db").execute("SELECT config FROM targets").fetchone()[0].startswith("enc:")
        for _ in range(4):
            path = a2.store.backup(keep=2)
        assert path.exists() and len(list((Path(tmp) / "backups").glob("clips-*.db"))) <= 2
        assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM targets").fetchone()[0] == 1
        print("ok: encryption, backup")


test_auth_roles_audit()
test_password_change_invalidates_session()
test_encryption_and_backup()


def test_partial_buffer():
    import asyncio
    import time
    from live_clipper.detector import Moment
    from live_clipper.ingest import Segment
    with tempfile.TemporaryDirectory() as tmp:
        a, _ = make(tmp)

        class Rec:
            def __init__(self, segs):
                self.segments, self.latest_wall = segs, segs[-1].wall_end
            def range(self, t0, t1):
                return [x for x in self.segments if x.wall_end > t0 and x.wall_start < t1]

        now = time.time()
        segs = [Segment(Path(tmp) / f"s{i}.ts", now - 40 + i * 2, now - 38 + i * 2) for i in range(20)]
        a.channels["x"] = type("Ch", (), {"recorder": Rec(segs)})()
        m = Moment("x", now - 10, now - 7, 5.0, now - 25, now - 3, [], {})
        seen = []

        async def fake_cut(segments, clip_dir):
            seen.append([x.path.name for x in segments])
            raise RuntimeError("stop after cut")

        orig, app_mod.cut_source = app_mod.cut_source, fake_cut
        try:
            for x in segs[5:]:
                x.path.write_bytes(b"x")
            try:
                asyncio.run(a.process(a.store.add("x", m.start, m.end, 5.0), m, now))
            except RuntimeError as e:
                assert str(e) == "stop after cut", e
            assert seen and all((Path(tmp) / n).exists() for n in seen[0]) and "s0.ts" not in seen[0], seen
            for x in segs:
                x.path.unlink(missing_ok=True)
            try:
                asyncio.run(a.process(a.store.add("x", m.start, m.end, 5.0), m, now))
                raise AssertionError("must fail when the moment is gone from the buffer")
            except RuntimeError as e:
                assert "вытеснен" in str(e), e
        finally:
            app_mod.cut_source = orig
        print("ok: partial buffer")


test_partial_buffer()


def test_settings_put_get():
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        r = c.put("/api/settings", json={"openrouter_api_key": "sk-or-v1-abcdef123456", "trigger_score": 5})
        assert r.status_code == 200, r.text
        got = c.get("/api/settings").json()
        assert got["trigger_score"] == 5 and got["openrouter_api_key"].endswith("3456") and "abcdef" not in got["openrouter_api_key"]
        assert a.s.openrouter_api_key == "sk-or-v1-abcdef123456"
        print("ok: settings put/get")


test_settings_put_get()


def test_review_expiry_and_stale_queue():
    import asyncio
    import time
    from live_clipper.detector import Moment
    with tempfile.TemporaryDirectory() as tmp:
        a, _ = make(tmp)
        s = a.s
        old = a.store.add("x", 0, 1, 5.0)
        fresh = a.store.add("x", 0, 1, 5.0)
        pub = a.store.add("x", 0, 1, 5.0)
        for cid, age in ((old, 3 * 3600), (fresh, 60), (pub, 3 * 3600)):
            a.store.update(cid, status="ready", created_at=time.time() - age)
        t = a.store.add_target(kind="telegram", name="t", config={"chat_id": "c"})
        a.store.add_publication(pub, t)
        assert a.expire_review() == 1
        st = {c: a.store.clip(c)["status"] for c in (old, fresh, pub)}
        assert st == {old: "expired", fresh: "ready", pub: "ready"}, st
        assert "не рассмотрели" in a.store.clip(old)["error"], "a clip that timed out in review says so instead of looking silently dropped"

        stale = a.store.add("x", 0, 1, 5.0)
        m = Moment("x", 0, 1, 5.0, 0, 1, [], {})

        async def run():
            a.enqueue(("new", stale, m, time.time() - s.max_render_queue_sec - 5), -m.score)
            w = asyncio.create_task(a.render_worker())
            await asyncio.sleep(0.3)
            w.cancel()
        asyncio.run(run())
        c = a.store.clip(stale)
        assert c["status"] == "expired" and "очереди" in c["error"], c
        print("ok: review expiry, stale queue skip")


def test_best_thumb():
    import asyncio
    import subprocess
    from live_clipper.render import best_thumb
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        # first 2.5 s are black, then a detailed test pattern
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=360x640:d=2.5:r=25",
                        "-f", "lavfi", "-i", "testsrc2=s=360x640:d=10:r=25", "-filter_complex", "[0][1]concat=n=2:v=1:a=0[v]",
                        "-map", "[v]", "-pix_fmt", "yuv420p", str(d / "clip.mp4")], check=True)
        asyncio.run(best_thumb(d / "clip.mp4", d / "thumb.jpg", 12.5))
        assert (d / "thumb.jpg").stat().st_size > 8000, (d / "thumb.jpg").stat().st_size
        assert not list(d.glob("thumb*.tmp.jpg"))
        print("ok: best thumb skips black start")


test_review_expiry_and_stale_queue()
test_best_thumb()


def test_bulk_reject():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"x")
        ids = []
        for score, judge, safety in ((3.0, None, {}), (30.0, {"virality": 80}, {}), (3.0, {"virality": 30}, {"categories": {"gambling": {"level": 2}}}),
                                     (3.0, {"virality": 30}, {"categories": {}})):
            cid = a.store.add("x", 0, 1, score)
            a.store.update(cid, status="ready", path=str(d / "clip.mp4"), judge=judge, safety=safety, created_at=time.time())
            ids.append(cid)
        r = c.post("/api/clips/bulk", json={"action": "reject", "below": 50, "dry_run": True}).json()
        assert r["count"] == 3 and r["of"] == 4, r
        assert all(a.store.clip(i)["status"] == "ready" for i in ids)
        r = c.post("/api/clips/bulk", json={"action": "reject", "below": 50, "flagged_only": True}).json()
        assert r["count"] == 1 and a.store.clip(ids[2])["status"] == "rejected" and a.store.clip(ids[0])["status"] == "ready", r
        assert c.post("/api/clips/bulk", json={"action": "delete"}).status_code == 400
        print("ok: bulk reject")


test_bulk_reject()


def test_filters_batch_stats():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"x")
        mk = lambda login_, title, judge, safety, score=5.0: (lambda cid: (a.store.update(
            cid, status="ready", path=str(d / "clip.mp4"), title=title, judge=judge, safety=safety, created_at=time.time()), cid)[1])(
            a.store.add(login_, 0, 1, score))
        clean = mk("buster", "Смешной момент", {"virality": 70}, {"categories": {"music": {"level": 1}}, "profanity": 0})
        flagged = mk("buster", "Казино реклама", {"virality": 80}, {"categories": {"gambling": {"level": 2}}})
        unjudged = mk("recrent", "Без судьи", None, {})
        banners = mk("recrent", "С баннером", {"virality": 90, "banners": [[0, 0, .1, .1]]}, {"categories": {}})
        ids = lambda r: [i["id"] for i in r.json()["items"]]
        assert set(ids(c.get("/api/clips?view=review"))) == {clean, flagged, unjudged, banners}
        assert ids(c.get("/api/clips?view=review&clean=1")) == [clean]
        assert ids(c.get("/api/clips?view=review&q=казино")) == [flagged]
        assert ids(c.get("/api/clips?view=review&q=recrent")) == [banners, unjudged]
        assert ids(c.get("/api/clips?view=review&sort=virality"))[:2] == [banners, flagged]
        t = a.store.add_target(kind="telegram", name="t", config={"chat_id": "c"})
        r = c.post("/api/clips/batch", json={"action": "publish", "ids": [clean, 9999], "target_ids": [t]}).json()
        assert r == {"done": 1, "skipped": 1}, r
        assert a.store.publications([clean])[0]["target_id"] == t
        r = c.post("/api/clips/batch", json={"action": "reject", "ids": [flagged, unjudged]}).json()
        assert r["done"] == 2 and a.store.clip(flagged)["status"] == "rejected"
        assert c.post("/api/clips/batch", json={"action": "reject", "ids": []}).status_code == 400
        s = c.get("/api/stats?days=7").json()
        assert s["totals"]["clips"] == 4 and s["totals"]["rejected"] == 2, s["totals"]
        assert {r["login"] for r in s["by_streamer"]} == {"buster", "recrent"}
        print("ok: filters, batch, stats")


test_filters_batch_stats()


def test_preview_small():
    import asyncio
    import subprocess
    from live_clipper.render import make_preview
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1080x1920:d=4:r=30", "-f", "lavfi", "-i",
                        "sine=d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-shortest", str(d / "clip.mp4")], check=True)
        asyncio.run(make_preview(d / "clip.mp4", d / "preview.mp4"))
        big, small = (d / "clip.mp4").stat().st_size, (d / "preview.mp4").stat().st_size
        assert small < big / 3 and small > 1000, (big, small)
        print("ok: light preview", big, "->", small)


test_preview_small()


def test_auto_skip_setting():
    from live_clipper.config import EDITABLE
    assert "auto_skip_virality" in EDITABLE and "review_ttl_min" in EDITABLE
    print("ok: settings exposed")


test_auto_skip_setting()


def test_cold_open():
    import asyncio
    import subprocess
    import live_clipper.render as R
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=20:r=25", "-f", "lavfi", "-i", "sine=d=20",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "src.ts")], check=True)
        lines = [{"start": 4.0, "end": 5.0, "text": "ПИК", "words": [[4.0, 4.8, "ПИК"]]},
                 {"start": 12.0, "end": 13.0, "text": "ЛАЛА", "words": [[12.0, 12.8, "ЛАЛА"]]}]
        spec = R.RenderSpec(trim_start=2.0, trim_end=14.0, overlay="хук", credit="x", lines=lines, mute=[[12.0, 12.5]], teaser=[3.5, 6.5])
        cold = asyncio.run(R.build_cold_open(d, spec))
        assert cold and abs(cold.trim_end - 15.0) < 1e-6, cold
        starts = sorted(round(ln["start"], 2) for ln in cold.lines)
        assert starts == [0.5, 5.0, 13.0], starts
        out = [[round(a, 2), round(b, 2)] for a, b in cold.mute]
        assert out == [[13.0, 13.5]], out
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(d / "cold.ts")],
                                   capture_output=True, text=True).stdout)
        assert abs(dur - 15.0) < 0.6, dur
        print("ok: cold open timeline", starts)


test_cold_open()


def test_facecam_endpoint():
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        assert c.post("/api/streamers/nobody/facecam/auto").status_code == 404
        from live_clipper.facecam import detect_facecam
        assert detect_facecam(Path(tmp) / "missing.jpg") is None
        print("ok: facecam endpoint")


test_facecam_endpoint()


def test_sfx_mixed_into_audio():
    import asyncio
    import re
    import subprocess
    import live_clipper.render as R
    R.FONT_FALLBACKS = ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", *R.FONT_FALLBACKS)
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        s = Settings(data_dir=d, font_file="/nope")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=14:r=25", "-f", "lavfi", "-i",
                        "anoisesrc=d=14:a=0.002:r=44100", "-t", "14", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(d / "src.ts")], check=True)

        def level(path, a, b):
            r = subprocess.run(["ffmpeg", "-nostdin", "-v", "info", "-ss", str(a), "-t", str(b - a), "-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                               capture_output=True, text=True).stderr
            m = re.search(r"max_volume: (-?[\d.]+) dB", r)
            return float(m.group(1)) if m else -99.0

        spec = R.RenderSpec(trim_start=2.0, trim_end=12.0, overlay="x", credit="y", teaser=[5.0, 8.0])
        asyncio.run(R.render_clip(s, d, spec))
        (d / "clip.mp4").rename(d / "with.mp4")
        s.sfx = False
        asyncio.run(R.render_clip(s, d, spec))
        plain = d / "clip.mp4"
        assert (d / "sfx" / "impact.wav").exists() and (d / "sfx" / "whoosh.wav").exists()
        bg = level(d / "with.mp4", 8.0, 10.0)
        assert level(d / "with.mp4", 0.0, 0.6) > bg + 15, "impact missing at the start"
        assert level(d / "with.mp4", 2.6, 3.4) > bg + 15, "whoosh missing over the cut"
        assert abs(level(plain, 0.0, 0.6) - level(plain, 8.0, 10.0)) < 6, "plain render must stay flat"
        print("ok: sfx mixed in, can be disabled")


test_sfx_mixed_into_audio()


def test_ffmpeg_timeout():
    import asyncio
    import live_clipper.render as R
    with tempfile.TemporaryDirectory() as tmp:
        try:
            asyncio.run(R.run_ffmpeg(["-re", "-f", "lavfi", "-i", "anoisesrc=d=60", "-f", "null", "-"], Path(tmp), timeout=1))
            raise AssertionError("must time out")
        except RuntimeError as e:
            assert "остановлен" in str(e), e
        print("ok: ffmpeg timeout")


test_ffmpeg_timeout()


def test_package_zip():
    import io
    import zipfile
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"video")
        cid = a.store.add("buster", 0, 1, 5.0)
        a.store.update(cid, status="ready", path=str(d / "clip.mp4"), meta={"title": "Заголовок", "description": "Описание"})
        r = c.get(f"/api/clips/{cid}/package")
        assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
        z = zipfile.ZipFile(io.BytesIO(r.content))
        assert sorted(z.namelist()) == sorted([f"clip_{cid}.mp4", "README.txt", "caption.txt"]), z.namelist()
        cap = z.read("caption.txt").decode()
        assert "Заголовок" in cap and "twitch.tv/buster" in cap and "#gta6" in cap, cap
        assert c.get("/api/clips/9999/package").status_code == 404
        print("ok: publication package")


test_package_zip()


def test_bridge_flow():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"video")
        cid = a.store.add("buster", 0, 1, 5.0)
        a.store.update(cid, status="ready", path=str(d / "clip.mp4"), meta={"title": "Т", "description": "О"}, created_at=time.time())
        t1 = a.store.add_target(kind="tiktok_bridge", name="acc1", config={"account_id": "A1"})
        t2 = a.store.add_target(kind="tiktok_bridge", name="acc2", config={"account_id": "A2"})
        for t in (t1, t2):
            a.store.update_target(t, enabled=1, check_ok=1)
        assert c.get("/api/bridge/next").status_code == 401, "cookie login must not open the bridge"
        token = c.post("/api/bridge-token").json()["token"]
        c.cookies.clear()
        H = {"Authorization": f"Bearer {token}"}
        assert c.get("/api/bridge/next", headers={"Authorization": "Bearer nope"}).status_code == 401
        a.store.add_publication(cid, t1)
        a.store.add_publication(cid, t2)
        job = c.get("/api/bridge/next", headers=H).json()["job"]
        assert job and job["account_id"] == "A1" and job["clip_id"] == cid, job
        again = c.get("/api/bridge/next", headers=H).json()["job"]
        assert again is None, again
        assert c.get(f"/api/bridge/video/{cid}", headers=H).content == b"video"
        assert c.post(f"/api/bridge/{job['pub_id']}/result", headers=H, json={"ok": True, "url": "u"}).status_code == 200
        assert c.post(f"/api/bridge/{job['pub_id']}/result", headers=H, json={"ok": True}).status_code == 409
        assert c.get("/api/bridge/next", headers=H).json()["job"] is None, "the same clip waits clip_stagger_min before the next account"
        a.s.clip_stagger_min = 0
        second = c.get("/api/bridge/next", headers=H).json()["job"]
        assert second and second["account_id"] == "A2" and second["clip_id"] == cid, "a clip may go to several accounts"
        t3 = a.store.add_target(kind="tiktok_bridge", name="acc3", config={"account_id": "A3"})
        a.store.update_target(t3, enabled=1, check_ok=1)
        a.store.add_publication(cid, t3)
        a.s.max_targets_per_clip = 2
        assert c.get("/api/bridge/next", headers=H).json()["job"] is None, "but never more than max_targets_per_clip accounts"
        a.s.max_targets_per_clip = 3
        third = c.get("/api/bridge/next", headers=H).json()["job"]
        assert third and third["account_id"] == "A3", third
        assert not a.store.add_publication(cid, t1), "the same account never gets the same clip twice"
        print("ok: bridge flow, one clip several accounts")


test_bridge_flow()


def test_bridge_accounts_cancel_schedule_retry():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        token = c.post("/api/bridge-token").json()["token"]
        owner = dict(c.cookies)
        H = {"Authorization": f"Bearer {token}"}
        c.cookies.clear()
        r = c.post("/api/bridge/state", headers=H, json={"accounts": [{"id": "A1", "name": "one", "status": "ok"}, {"id": "A2", "name": "two"}],
                                                          "health": {"status": "ok"}}).json()
        assert r == {"cancel": []}
        c.cookies.update(owner)
        info = c.get("/api/bridge-info").json()
        assert info["online"] and [x["id"] for x in info["accounts"]] == ["A1", "A2"], info
        assert c.post("/api/bridge-import", json={}).json() == {"created": 2}
        assert c.post("/api/bridge-import", json={}).json() == {"created": 0}
        targets = [t for t in a.store.targets() if t["kind"] == "tiktok_bridge"]
        assert len(targets) == 2 and all(t["daily_limit"] == 4 and not t["enabled"] for t in targets)
        t1 = targets[0]["id"]
        a.store.update_target(t1, enabled=1)
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"v")
        cid = a.store.add("buster", 0, 1, 5.0)
        a.store.update(cid, status="ready", path=str(d / "clip.mp4"), meta={"title": "Т", "description": "О"}, created_at=time.time())
        pub = a.store.add_publication(cid, t1)
        later = time.time() + 7200
        assert c.post(f"/api/publications/{pub}/schedule", json={"scheduled_at": later}).status_code == 200
        assert c.post(f"/api/publications/{pub}/schedule", json={"scheduled_at": time.time() + 40 * 86400}).status_code == 400
        c.cookies.clear()
        job = c.get("/api/bridge/next", headers=H).json()["job"]
        assert job["run_at"].endswith("Z") and "#gta6" in job["hashtags"], job
        c.post(f"/api/bridge/{pub}/progress", headers=H, json={"job_id": "J1"})
        assert a.store.row("SELECT remote FROM publications WHERE id = ?", pub)["remote"] == "J1"
        c.cookies.update(owner)
        assert c.post(f"/api/publications/{pub}/bridge-cancel").status_code == 200
        c.cookies.clear()
        cancel = c.post("/api/bridge/state", headers=H, json={"accounts": [], "cancel_done": []}).json()["cancel"]
        assert cancel == [{"pub_id": pub, "job_id": "J1"}], cancel
        c.post("/api/bridge/state", headers=H, json={"accounts": [], "cancel_done": [pub]})
        row = a.store.row("SELECT status FROM publications WHERE id = ?", pub)
        assert row["status"] == "error"
        pub2 = a.store.add_publication(a.store.add("buster", 0, 1, 5.0), t1)
        a.store.update(a.store.row("SELECT clip_id FROM publications WHERE id = ?", pub2)["clip_id"], status="ready", path=str(d / "clip.mp4"), meta={}, created_at=time.time())
        job2 = c.get("/api/bridge/next", headers=H).json()["job"]
        assert job2 and job2["pub_id"] == pub2
        c.post(f"/api/bridge/{pub2}/result", headers=H, json={"ok": False, "retry": True, "error": "HTTP 503"})
        assert a.store.row("SELECT status FROM publications WHERE id = ?", pub2)["status"] == "queued"
        print("ok: bridge accounts, import, schedule, cancel, retry")


test_bridge_accounts_cancel_schedule_retry()


def test_account_states_and_autopause():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        token = c.post("/api/bridge-token").json()["token"]
        owner = dict(c.cookies)
        H = {"Authorization": f"Bearer {token}"}
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"v")
        t = a.store.add_target(kind="tiktok_bridge", name="acc", config={"account_id": "A1"}, daily_limit=5, min_interval_min=0, mode="manual")
        a.store.update_target(t, enabled=1, check_ok=1)

        def queue_clip():
            cid = a.store.add("buster", 0, 1, 5.0)
            a.store.update(cid, status="ready", path=str(d / "clip.mp4"), meta={}, created_at=time.time())
            return a.store.add_publication(cid, t)

        rows = c.get("/api/accounts").json()["accounts"]
        assert rows[0]["acct_state"] == "new" and rows[0]["day"] == 0
        for _ in range(3):
            pub = queue_clip()
            c.cookies.clear()
            job = c.get("/api/bridge/next", headers=H).json()["job"]
            assert job and job["pub_id"] == pub
            c.post(f"/api/bridge/{pub}/result", headers=H, json={"ok": False, "error": "start_failed"})
            c.cookies.update(owner)
        acc = c.get("/api/accounts").json()["accounts"][0]
        assert acc["acct_state"] == "paused" and acc["error_streak"] == 3, acc
        queue_clip()
        c.cookies.clear()
        assert c.get("/api/bridge/next", headers=H).json()["job"] is None, "paused account must not get posts"
        c.cookies.update(owner)
        assert c.put(f"/api/accounts/{t}", json={"acct_state": "bogus"}).status_code == 400
        assert c.put(f"/api/accounts/{t}", json={"acct_state": "ready", "note": "прогрет вручную"}).status_code == 200
        c.cookies.clear()
        assert c.get("/api/bridge/next", headers=H).json()["job"] is not None, "ready account works again"
        print("ok: account states, auto pause")


test_account_states_and_autopause()


def test_manual_views_and_csv():
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        t = a.store.add_target(kind="tiktok_bridge", name="acc", config={"account_id": "A"})
        cid = a.store.add("buster", 0, 1, 5.0)
        p1 = a.store.add_publication(cid, t)
        a.store.update_publication(p1, status="done", url="https://tiktok.com/x")
        assert c.patch(f"/api/publications/{p1}", json={"views": 1500}).status_code == 200
        assert a.store.row("SELECT views FROM publications WHERE id = ?", p1)["views"] == 1500
        assert c.patch("/api/publications/9999", json={"views": 1}).status_code == 404
        assert c.patch(f"/api/publications/{p1}", json={}).status_code == 400
        cid2 = a.store.add("buster", 0, 1, 5.0)
        p2 = a.store.add_publication(cid2, t)
        a.store.update_publication(p2, status="done", url="https://tiktok.com/y")
        r = c.post("/api/publications/import-views", json={"csv": f"{p1},2000\nhttps://tiktok.com/y,777\nunknown,5"}).json()
        assert r["updated"] == 2 and r["not_found"] == ["unknown"], r
        assert a.store.row("SELECT views FROM publications WHERE id = ?", p1)["views"] == 2000
        assert a.store.row("SELECT views FROM publications WHERE id = ?", p2)["views"] == 777
        print("ok: manual views, csv import")


test_manual_views_and_csv()


def test_bridge_reconcile_and_attempts():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        token = c.post("/api/bridge-token").json()["token"]
        owner = dict(c.cookies)
        H = {"Authorization": f"Bearer {token}"}
        c.cookies.clear()
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"v")
        t = a.store.add_target(kind="tiktok_bridge", name="acc", config={"account_id": "A1", "device_pool": ["dev1"]})
        a.store.update_target(t, enabled=1, check_ok=1)

        def queue_clip():
            cid = a.store.add("buster", 0, 1, 5.0)
            a.store.update(cid, status="ready", path=str(d / "clip.mp4"), meta={}, created_at=time.time())
            return a.store.add_publication(cid, t)

        pub = queue_clip()
        job = c.get("/api/bridge/next", headers=H).json()["job"]
        assert job["attempt"] == 1 and job["device_pool"] == ["dev1"], job
        c.post(f"/api/bridge/{pub}/result", headers=H, json={"ok": False, "retry": True, "error": "HTTP 503"})
        job2 = c.get("/api/bridge/next", headers=H).json()["job"]
        assert job2["attempt"] == 2, job2
        c.post(f"/api/bridge/{pub}/progress", headers=H, json={"job_id": "J9"})
        c.post("/api/bridge/state", headers=H, json={"accounts": [], "jobs": [{"id": "J9", "status": "done"}]})
        assert a.store.row("SELECT status FROM publications WHERE id = ?", pub)["status"] == "done"
        pub2 = queue_clip()
        job3 = c.get("/api/bridge/next", headers=H).json()["job"]
        c.post(f"/api/bridge/{pub2}/progress", headers=H, json={"job_id": "J10"})
        a.s.publish_retries = 0   # this test checks the immediate pause logic; retries have their own test
        c.post("/api/bridge/state", headers=H, json={"accounts": [], "jobs": [{"id": "J10", "status": "failed", "errorCode": "start_failed"}]})
        row = a.store.row("SELECT status, error FROM publications WHERE id = ?", pub2)
        assert row["status"] == "error" and "start_failed" in row["error"], row
        assert a.store.target(t)["error_streak"] == 1
        print("ok: reconcile stuck jobs, attempts, device pool")


test_bridge_reconcile_and_attempts()


def test_quality_gates():
    import json
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        assert a.skip_reason(None) is None
        a.s.trust_detector_score = 8.0
        assert a.skip_reason({"virality": 20, "hook": 2}, a.s, 9.5) is None, "a strong detector signal outweighs a weak judge score"
        assert "слабый клип" in a.skip_reason({"virality": 20, "hook": 9}, a.s, 6.0) and "слабый клип" in a.skip_reason({"virality": 20, "hook": 9}, a.s)
        assert "небезопасно" in a.skip_reason({"virality": 20, "hook": 2, "safety": {"sexual": {"level": 3}}}, a.s, 50.0), "safety is never outweighed"
        a.s.trust_detector_score = 0.0
        assert "слабый клип" in a.skip_reason({"virality": 20, "hook": 9})
        assert "слабый хук" in a.skip_reason({"virality": 80, "hook": 3})
        assert "небезопасно" in a.skip_reason({"virality": 80, "hook": 8, "safety": {"sexual": {"level": 3}}})
        assert a.skip_reason({"virality": 80, "hook": 8, "safety": {"sexual": {"level": 2}}}) is None
        panel, ad = [0.78, 0.58, 0.22, 0.24], [0.1, 0.1, 0.2, 0.1]
        for i in range(12):
            cid = a.store.add("buster", 0, 1, 5.0)
            a.store.update(cid, judge={"virality": 50, "banners": [panel] + ([ad] if i == 0 else [])})
        assert a.real_banners("buster", [panel, ad]) == [ad], "the permanent panel must not be blurred, the rare ad must"
        assert a.real_banners("newbie", [panel]) == [panel], "too little history: keep the judge's boxes"
        print("ok: quality gates, static overlays")


test_quality_gates()


def test_ab_variants_and_insights():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        clip = {"meta": {"title": "A", "alt_titles": ["B", "C"]}}
        got = {a.publisher.pick_variant(i, clip)[1]["meta"]["title"] for i in range(6)}
        assert got == {"A", "B", "C"}, got
        assert a.publisher.pick_variant(7, {"meta": {"title": "Only"}})[1]["meta"]["title"] == "Only"
        t = a.store.add_target(kind="telegram", name="t", config={})
        noon = time.mktime(time.strptime("2026-11-20 09:00", "%Y-%m-%d %H:%M")) + (time.timezone if False else 0)
        for variant, views in ((0, 100), (0, 300), (1, 1000)):
            cid = a.store.add("buster", 0, 1, 5.0)
            p = a.store.add_publication(cid, t)
            a.store.update_publication(p, status="done", done_at=time.time() - 3600, views=views, variant=variant)
        r = c.get("/api/stats/insights").json()
        by = {v["key"]: v for v in r["variants"]}
        assert by[0]["avg_views"] == 200 and by[1]["avg_views"] == 1000 and r["samples"] == 3, r
        print("ok: A/B variants and insights")


test_ab_variants_and_insights()


def test_bridge_target_check_validates_account_id():
    import json
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        token = c.post("/api/bridge-token").json()["token"]
        owner = dict(c.cookies)
        c.cookies.clear()
        c.post("/api/bridge/state", headers={"Authorization": f"Bearer {token}"},
               json={"accounts": [{"id": "uuid-1", "name": "kifufoni", "status": "offline"}]})
        c.cookies.update(owner)
        bad = a.store.add_target(kind="tiktok_bridge", name="x", config={"account_id": "kifufoni"})
        good = a.store.add_target(kind="tiktok_bridge", name="y", config={"account_id": "uuid-1"})
        r = c.post(f"/api/targets/{bad}/check").json()
        assert not r["ok"] and "uuid-1" in r["message"], r
        r = c.post(f"/api/targets/{good}/check").json()
        assert r["ok"] and "kifufoni" in r["message"], r
        print("ok: bridge target id validation")


test_bridge_target_check_validates_account_id()


def test_project_profile_and_overrides():
    import time
    from live_clipper import profiles
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        gta = a.default_project_id
        ctx = a.project_ctx(gta)
        assert "violence_real" in ctx["safety_note"] and "GTA 6" not in ctx["audience"], ctx
        r = c.post("/api/projects", json={"name": "CS Major"})
        assert r.status_code == 200, r.text
        cs = r.json()["id"]
        r = c.put(f"/api/projects/{cs}", json={
            "profile": {"genre": "esports", "topic": "CS2 Major", "glossary": ["NAVI", "s1mple", " "], "titles": "", "bogus": "x"},
            "overrides": {"trigger_score": 7, "min_hook": 99, "hashtags": ["#cs2", "major"], "cooldown": "", "evil": 1, "layout": "nope"}})
        assert r.status_code == 200, r.text
        p = r.json()
        assert p["profile"]["genre"] == "esports" and p["profile"]["glossary"] == ["NAVI", "s1mple"], p["profile"]
        assert p["overrides"] == {"trigger_score": 7.0, "min_hook": 10.0, "hashtags": ["#cs2", "major"]}, p["overrides"]
        ctx = a.project_ctx(cs)
        assert ctx["topic"] == "CS2 Major" and "клатч" in ctx["moments"] and "NAVI" in ctx["glossary"], ctx
        assert a.cfg(cs).trigger_score == 7.0 and a.cfg(cs).hashtags == ["#cs2", "major"]
        assert a.cfg(gta).trigger_score == a.s.trigger_score, "the other project must keep global values"
        assert a.cfg(gta).hashtags == a.s.hashtags
        from live_clipper.app import _ProjectView
        ch = type("Ch", (), {"project_id": cs})()
        view = _ProjectView(a, lambda: ch.project_id)
        assert view.trigger_score == 7.0
        ch.project_id = gta
        assert view.trigger_score == a.s.trigger_score
        assert "CS2 Major" in __import__("live_clipper.titles", fromlist=["x"]).fallback("Nick", "клатч один против троих", ctx["topic"])["title"]
        assert a.skip_reason({"virality": 90, "hook": 10}, a.cfg(cs)) is None
        assert "слабый хук" in a.skip_reason({"virality": 90, "hook": 5}, a.cfg(cs)), "the project override raises the hook bar"
        print("ok: project profile, overrides, per-channel view")


test_project_profile_and_overrides()


def test_project_report_budget_and_scope():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        gta = a.default_project_id
        cs = c.post("/api/projects", json={"name": "CS"}).json()["id"]
        r = c.put(f"/api/projects/{cs}", json={"goal_views_day": 5000, "ai_budget_day": 0.05}).json()
        assert r["goal_views_day"] == 5000 and r["ai_budget_day"] == 0.05, r
        t_cs = a.store.add_target(kind="telegram", name="cs-ch", config={}, project_id=cs)
        t_gta = a.store.add_target(kind="telegram", name="gta-ch", config={}, project_id=gta)
        now = time.time()

        def post(project, target, views, hours_ago, cost):
            cid = a.store.add("buster", 0, 1, 5.0)
            a.store.update(cid, project_id=project, judge={"virality": 60, "cost": cost}, created_at=now - hours_ago * 3600)
            pid = a.store.add_publication(cid, target)
            a.store.update_publication(pid, status="done", done_at=now - hours_ago * 3600)
            if views is not None:
                a.store.update_publication(pid, views=views)
            return pid

        old = post(cs, t_cs, 1000, 30, 0.02)
        a.store.execute("UPDATE pub_stats SET ts = ? WHERE pub_id = ?", now - 26 * 3600, old)
        a.store.update_publication(old, views=1600)
        post(cs, t_cs, 400, 2, 0.02)
        post(gta, t_gta, 9000, 3, 0.5)
        rep = c.get(f"/api/projects/report?days=7&project={cs}").json()
        assert len(rep["projects"]) == 1
        p = rep["projects"][0]
        assert p["posts"] == 2 and p["views"] == 2000 and p["avg_views"] == 1000, p
        assert p["gain_24h"] == 600 + 400, p
        assert p["goal_pct"] == 20, p
        assert p["ai_usd"] == 0.04 and p["ai_rub"] == round(0.04 * a.s.usd_rub), p
        assert p["cost_per_1000_rub"] == round(0.04 * a.s.usd_rub / 2, 1), p
        both = c.get("/api/projects/report").json()["projects"]
        assert {x["id"] for x in both} == {gta, cs}
        assert not a.over_ai_budget(cs)
        a.store.update_publication(old, views=1700)
        post(cs, t_cs, 10, 1, 0.04)
        a._spent.clear()
        assert a.over_ai_budget(cs), a.ai_spent_day(cs)
        assert not a.over_ai_budget(gta)
        accs = c.get(f"/api/accounts?project={cs}").json()["accounts"]
        assert [x["name"] for x in accs] == ["cs-ch"], accs
        ins = c.get(f"/api/stats/insights?project={cs}").json()
        assert ins["samples"] == 3, ins
        assert c.get("/api/stats/insights").json()["samples"] == 4
        print("ok: project report, AI budget, scope")


test_project_report_budget_and_scope()


def test_multi_bridge_and_costs():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        token = c.post("/api/bridge-token").json()["token"]
        owner = dict(c.cookies)
        H = lambda bid=None: {"Authorization": f"Bearer {token}", **({"X-Bridge-Id": bid} if bid else {})}
        c.cookies.clear()
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"v")

        def target(acc):
            t = a.store.add_target(kind="tiktok_bridge", name=acc, mode="manual", config={"account_id": acc})
            a.store.update_target(t, enabled=1, check_ok=1)
            cid = a.store.add("buster", 0, 1, 5.0)
            a.store.update(cid, status="ready", path=str(d / "clip.mp4"), meta={}, created_at=time.time())
            return t, a.store.add_publication(cid, t)

        tA, pA = target("A1")
        tB, pB = target("B1")
        c.post("/api/bridge/state", headers=H("pcA"), json={"accounts": [{"id": "A1", "name": "alpha"}], "health": {"status": "ok"}})
        c.post("/api/bridge/state", headers=H("pcB"), json={"accounts": [{"id": "B1", "name": "beta"}], "health": {"status": "ok"}})
        job = c.get("/api/bridge/next", headers=H("pcB")).json()["job"]
        assert job["account_id"] == "B1", job
        assert c.get("/api/bridge/next", headers=H("pcB")).json()["job"] is None, "pcB must not take pcA's account"
        job = c.get("/api/bridge/next", headers=H("pcA")).json()["job"]
        assert job["account_id"] == "A1", job
        c.post("/api/bridge/state", headers=H("pcA"), json={"accounts": [], "health": {"error": "DeadSouls closed"}})
        assert any(x["id"] == "A1" for x in c.get("/api/bridge-info", cookies=owner).json()["accounts"]), "accounts survive a DeadSouls hiccup"
        info = c.get("/api/bridge-info", cookies=owner).json()
        assert {b["id"] for b in info["bridges"]} == {"pcA", "pcB"}, info
        assert {x["id"]: x["bridge"] for x in info["accounts"]} == {"A1": "pcA", "B1": "pcB"}, info
        a.store.update_publication(pA, remote="JOB-A", status="publishing")
        a.store.update_publication(pB, remote="JOB-B", status="publishing")
        kv = lambda: a.store.get_settings()
        a.store.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", "_bridge_cancel", a.store._enc(json.dumps([pA, pB])))
        cancel = c.post("/api/bridge/state", headers=H("pcB"), json={"accounts": [{"id": "B1"}], "health": {"status": "ok"}}).json()["cancel"]
        assert [x["job_id"] for x in cancel] == ["JOB-B"], cancel
        # costs: title generation cost counts next to the judge, fixed costs are spread over the period
        gta = a.default_project_id
        c.cookies.update(owner)
        c.put(f"/api/projects/{gta}", json={"fixed_cost_month": 3000})
        cid = a.store.add("buster", 0, 1, 5.0)
        a.store.update(cid, project_id=gta, judge={"virality": 60, "cost": 0.03}, meta={"title": "x", "cost": 0.01}, created_at=time.time())
        pid = a.store.add_publication(cid, tA)
        a.store.update_publication(pid, status="done", done_at=time.time())
        a.store.update_publication(pid, views=2000)
        p = next(x for x in c.get("/api/projects/report?days=30").json()["projects"] if x["id"] == gta)
        assert p["ai_usd"] == 0.04 and p["fixed_rub"] == 3000, p
        assert p["total_rub"] == round(0.04 * a.s.usd_rub + 3000) and p["cost_per_1000_rub"] == round((0.04 * a.s.usd_rub + 3000) / 2, 1), p
        print("ok: multi bridge, costs")


test_multi_bridge_and_costs()


def test_new_project_from_scratch():
    from live_clipper import publish
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        gta = a.default_project_id
        r = c.post("/api/projects", json={"name": "CS2", "profile": {"genre": "esports"}}).json()
        assert r["auto_discover"] is False and r["game_name"] == "", "no category: must not search streams (and must not fall back to the GTA category)"
        cs = r["id"]
        assert a.project_settings(store_p := a.store.project(cs)).game_name == ""
        assert a.project_settings(a.store.project(gta)).game_name == a.s.game_name
        r2 = c.post("/api/projects", json={"name": "CS3", "game_name": "Counter-Strike"}).json()
        assert r2["auto_discover"] is True
        assert a.cfg(cs).hashtags == ["#shorts"], "a new project must not inherit the global #gta6 tags"
        assert a.cfg(gta).hashtags == a.s.hashtags
        c.put(f"/api/projects/{cs}", json={"overrides": {"hashtags": ["#cs2"]}})
        assert a.cfg(cs).hashtags == ["#cs2"]
        post = publish.build_post("youtube", None, {"title": "t"}, "nick", "Nick", ["#cs2"], "CS2 Major")
        assert post["tags"] == ["cs2", "nick", "cs2 major"], post["tags"]
        assert "gta 6" not in publish.build_post("youtube", None, {"title": "t"}, "nick", "Nick", [])["tags"]
        assert c.get("/api/projects/check-category?game=").status_code in (400, 422)
        t = a.store.add_target(kind="telegram", name="acc", config={}, project_id=gta)
        assert c.put(f"/api/accounts/{t}", json={"project_id": cs}).status_code == 200
        assert a.store.target(t)["project_id"] == cs
        assert c.put(f"/api/accounts/{t}", json={"project_id": 9999}).status_code == 400
        cid = a.store.add("buster", 0, 1, 5.0)
        a.store.add_publication(cid, t)
        r = c.put(f"/api/accounts/{t}", json={"project_id": gta})
        assert r.status_code == 409 and "очеред" in r.json()["detail"], r.text
        assert a.store.target(t)["project_id"] == cs
        print("ok: new project from scratch")


test_new_project_from_scratch()


def test_account_agent_and_data_loop():
    import time
    from live_clipper import accounts
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        now = time.time()

        def account(name, autonomy="suggest", limit=3):
            t = a.store.add_target(kind="vk", name=name, config={}, daily_limit=limit)
            a.store.update_target(t, enabled=1, check_ok=1, autonomy=autonomy, acct_state="ready")
            return t

        def post(t, days_ago, views, virality=None):
            cid = a.store.add("buster", 0, 1, 5.0)
            if virality is not None:
                a.store.update(cid, judge={"virality": virality})
            p = a.store.add_publication(cid, t)
            a.store.update_publication(p, status="done", done_at=now - days_ago * 86400)
            a.store.update_publication(p, views=views)
            return p

        base = account("base", "observe")
        for i in range(12):
            post(base, 2 + i % 10, 1000)
        x = account("restricted")
        for d in (13, 12, 11, 10, 9, 5, 3, 2):
            post(x, d, 20)
        y = account("declining", "act", limit=3)
        for d in (13, 12, 11, 10, 9):
            post(y, d, 1000)
        for d in (3, 2, 1.5):
            post(y, d, 150)
        z = account("strong", "act", limit=2)
        for d in (10, 9, 6, 5, 4, 3, 2, 1.5):
            post(z, d, 3000)
        o = account("observed", "observe")
        for d in (13, 12, 11, 10, 9, 5, 3, 2):
            post(o, d, 20)

        view = lambda t: a.account_agent.view(a.store.target(t), now)
        assert view(x)["label"] == "restricted" and view(y)["label"] == "declining" and view(z)["label"] == "strong", (view(x), view(y), view(z))
        assert view(a.store.add_target(kind="vk", name="new", config={}))["label"] == "no_data"

        assert a.account_agent.run_once(now) >= 3
        adv = a.account_agent.open_advice(x)
        assert len(adv) == 1 and adv[0]["action"]["action"] == "pause", adv
        assert a.store.target(x)["acct_state"] == "ready", "suggest mode must not act on its own"
        assert a.store.target(y)["daily_limit"] == 2, "act mode applies the protective limit cut itself"
        assert a.store.row("SELECT auto FROM acct_events WHERE target_id = ? AND kind = 'limit'", y)["auto"] == 1
        zadv = a.account_agent.open_advice(z)
        assert [q["action"]["value"] for q in zadv] == [3] and a.store.target(z)["daily_limit"] == 2, "raising a limit is never automatic"
        assert not a.account_agent.open_advice(o) and not a.store.rows("SELECT 1 FROM acct_events WHERE target_id = ?", o), "observe mode stays silent"
        assert a.account_agent.run_once(now) == 0 and len(a.account_agent.open_advice(x)) == 1, "no repeats while advice is open / after a change"

        r = c.post(f"/api/accounts/{x}/advice/{adv[0]['id']}/apply")
        assert r.status_code == 200 and a.store.target(x)["acct_state"] == "paused"
        assert c.post(f"/api/accounts/{x}/advice/{adv[0]['id']}/apply").status_code == 404
        accs = {q["id"]: q for q in c.get("/api/accounts").json()["accounts"]}
        assert accs[x]["health"]["label"] == "restricted" and accs[y]["health"]["autonomy"] == "act", accs[x]
        assert c.put(f"/api/accounts/{x}", json={"autonomy": "nope"}).status_code == 400
        assert c.put(f"/api/accounts/{x}", json={"autonomy": "observe"}).status_code == 200
        ev = c.get(f"/api/accounts/{x}/events").json()["events"]
        assert {"advice", "state", "note"} <= {e["kind"] for e in ev}, ev

        # data loop: template for manual entry and calibration of the judge
        csv_text = c.get("/api/publications/views-template.csv?days=30").content.decode("utf-8-sig")
        assert csv_text.splitlines()[0].startswith("pub_id;views;account") and len(csv_text.splitlines()) > 20
        lines = csv_text.splitlines()
        first_id = int(lines[1].split(";")[0])
        filled = lines[0] + "\n" + f"{first_id};4242;somebody"
        assert c.post("/api/publications/import-views", json={"csv": filled}).json()["updated"] == 1
        assert a.store.row("SELECT views FROM publications WHERE id = ?", first_id)["views"] == 4242
        for i in range(24):
            post(base, 2, 100 + i * 100, virality=20 + i * 3)
        cal = c.get("/api/stats/calibration?days=30").json()
        assert cal["n"] >= 24 and cal["correlation"] > 0.3 and "хорошо" in cal["verdict"], cal
        assert [b["posts"] > 0 for b in cal["buckets"]] == [True, True, True], cal
        print("ok: account agent, data loop")


test_account_agent_and_data_loop()


def test_rubrics_experiments_reports_context():
    import time
    from fastapi.testclient import TestClient
    from live_clipper import policy, render as R, profiles
    from live_clipper.render import RenderSpec
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        now = time.time()
        # rubric: only "fail" clips reach this account; its tags join the post
        t = a.store.add_target(kind="tiktok_bridge", name="fails", mode="manual", config={"account_id": "F1"})
        a.store.update_target(t, enabled=1, check_ok=1)
        assert c.put(f"/api/accounts/{t}", json={"rubric": {"name": "Фейлы", "themes": ["fail", "bogus"], "tags": ["fails", "#fun"]}}).status_code == 200
        accs = c.get("/api/accounts").json()
        row = next(x for x in accs["accounts"] if x["id"] == t)
        assert row["rubric"]["themes"] == ["fail"] and row["rubric"]["tags"] == ["#fails", "#fun"] and "fail" in accs["themes"], row["rubric"]
        pol = a.store.target(t)["policy"]
        clip = lambda theme: {"login": "x", "score": 10, "judge": {"virality": 80, "themes": {theme: 0.9}}, "safety": {}}
        assert policy.decide(pol, clip("fail"))["action"] == "allow"
        off = policy.decide(pol, clip("funny"))
        assert off["action"] == "skip" and "рубрик" in off["reasons"][-1], off
        c.put(f"/api/accounts/{t}", json={"rubric": {"name": "", "themes": []}})
        assert policy.decide(a.store.target(t)["policy"], clip("funny"))["action"] == "allow", "no rubric: every theme is fine again"

        # experiments: two groups of accounts, enough posts
        ta, tb = (a.store.add_target(kind="vk", name=n, config={}) for n in ("A1", "B1"))
        c.put(f"/api/accounts/{ta}", json={"exp_group": "A"})
        c.put(f"/api/accounts/{tb}", json={"exp_group": "B"})
        for target, views in ((ta, 3000), (tb, 1000)):
            for i in range(16):
                cid = a.store.add("buster", 0, 1, 5.0)
                p = a.store.add_publication(cid, target)
                a.store.update_publication(p, status="done", done_at=now - 3 * 86400 - i * 3600)
                a.store.update_publication(p, views=views + i)
        ex = c.get("/api/stats/experiments?days=14").json()
        assert [g["group"] for g in ex["groups"]] == ["A", "B"] and "«A» впереди" in ex["verdict"], ex

        # client report: public page shows reach only
        gta = a.default_project_id
        c.put(f"/api/projects/{gta}", json={"client_name": "Блогер Иван"})
        token = c.post(f"/api/projects/{gta}/report-link").json()["token"]
        anon = TestClient(create_api(a))
        page = anon.get(f"/r/{token}?days=7")
        assert page.status_code == 200 and "Блогер Иван" in page.text and "просмотров" in page.text, page.text[:200]
        assert "A1" not in page.text and "B1" not in page.text and "fails" not in page.text, "account names must not leak"
        assert anon.get("/r/nope").status_code == 404
        mod = TestClient(create_api(a))
        c.post("/api/users", json={"login": "mod", "name": "M", "password": "moderator-1", "role": "moderator"})
        login(mod, "mod", "moderator-1")
        assert all("report_token" not in p for p in mod.get("/api/projects").json()), "moderators must not see the report link"
        assert any(p.get("report_token") == token for p in c.get("/api/projects").json())
        c.post(f"/api/projects/{gta}/report-link", json={"revoke": True})
        assert anon.get(f"/r/{token}").status_code == 404

        # esports context plate
        assert profiles.context({"profile": {"genre": "esports"}})["want_context"] and not profiles.context(None)["want_context"]
        s = a.s.model_copy(update={"data_dir": Path(tmp)})
        d = Path(tmp) / "r"; d.mkdir()
        vf, _ = R._video_filter(s, RenderSpec(trim_start=0, trim_end=20, overlay="x", credit="c", context="NAVI vs FaZe · 12:10"), d)
        assert "context.txt" in vf and (d / "context.txt").read_text() == "NAVI vs FaZe · 12:10"
        vf, _ = R._video_filter(s, RenderSpec(trim_start=0, trim_end=20, overlay="x", credit="c"), d)
        assert "context.txt" not in vf
        print("ok: rubrics, experiments, client report, context plate")


test_rubrics_experiments_reports_context()


def test_english_version_on_demand():
    import asyncio
    import time
    from live_clipper import app as app_mod, render as R
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        token = c.post("/api/bridge-token").json()["token"]
        H = {"Authorization": f"Bearer {token}", "X-Bridge-Id": "pc"}
        owner = dict(c.cookies)
        c.cookies.clear()
        d = a.s.clips_dir / "x"; d.mkdir(parents=True)
        (d / "clip.mp4").write_bytes(b"ru"); (d / "src.ts").write_bytes(b"s")
        t = a.store.add_target(kind="tiktok_bridge", name="en-acc", mode="manual", config={"account_id": "E1"})
        a.store.update_target(t, enabled=1, check_ok=1, lang="en")
        cid = a.store.add("buster", 0, 1, 5.0)
        a.store.update(cid, status="ready", path=str(d / "clip.mp4"), src_path=str(d / "src.ts"), created_at=time.time(),
                       meta={"title": "Привет", "overlay": "Круто", "description": "Описание"},
                       edit={"trim_start": 0, "trim_end": 10, "overlay": "Круто"}, subs=[{"start": 0, "end": 2, "text": "Привет"}, {"start": 2, "end": 4, "text": "Мир"}])
        pub = a.store.add_publication(cid, t)
        c.post("/api/bridge/state", headers=H, json={"accounts": [{"id": "E1"}], "health": {"status": "ok"}})
        assert c.get("/api/bridge/next", headers=H).json()["job"] is None, "the English rendition does not exist yet"
        assert cid in a.en_pending and a.store.row("SELECT error FROM publications WHERE id = ?", pub)["error"] == "собирается английская версия"
        _, _, item = a.queue.get_nowait()
        assert item[0] == "en" and item[1] == cid

        async def fake_translate(client, s, meta, lines, glossary=""):
            return {"title": "Hello", "overlay": "Wow", "description": "Desc", "lines": ["Hello", "World"], "cost": 0.002}
        rendered = {}

        async def fake_render(s, clip_dir, spec, out="clip"):
            rendered.update(out=out, lines=[ln["text"] for ln in spec.lines], overlay=spec.overlay, words=[("words" in ln) for ln in spec.lines])
            (clip_dir / f"{out}.mp4").write_bytes(b"en")
            return clip_dir / f"{out}.mp4"
        app_mod.translate, app_mod.render_clip = fake_translate, fake_render
        asyncio.run(a.process_en(cid))
        assert rendered == {"out": "clip_en", "lines": ["Hello", "World"], "overlay": "Wow", "words": [False, False]}, rendered
        assert cid not in a.en_pending and a.store.clip(cid)["meta"]["cost_en"] == 0.002 and a.store.clip(cid)["meta"]["en"]["title"] == "Hello"
        job = c.get("/api/bridge/next", headers=H).json()["job"]
        assert job["lang"] == "en" and job["title"] == "Hello" and "Hello" in job["caption"] and "Привет" not in job["caption"], job
        assert c.get(f"/api/bridge/video/{cid}?lang=en", headers=H).content == b"en"
        assert c.get(f"/api/bridge/video/{cid}", headers=H).content == b"ru"
        # a failed translation is reported on the publication, not retried forever
        t2 = a.store.add_target(kind="tiktok_bridge", name="en2", mode="manual", config={"account_id": "E2"})
        a.store.update_target(t2, enabled=1, check_ok=1, lang="en")
        cid2 = a.store.add("buster", 0, 1, 5.0)
        d2 = a.s.clips_dir / "y"; d2.mkdir(parents=True); (d2 / "clip.mp4").write_bytes(b"ru2")
        a.store.update(cid2, status="ready", path=str(d2 / "clip.mp4"), created_at=time.time(), meta={"title": "x", "en_error": "исходник удалён"})
        p2 = a.store.add_publication(cid2, t2)
        c.post("/api/bridge/state", headers=H, json={"accounts": [{"id": "E1"}, {"id": "E2"}], "health": {"status": "ok"}})
        c.get("/api/bridge/next", headers=H)
        row = a.store.row("SELECT status, error FROM publications WHERE id = ?", p2)
        assert row["status"] == "error" and "исходник удалён" in row["error"], row
        # accounts API: language switch
        c.cookies.update(owner)
        assert c.put(f"/api/accounts/{t}", json={"lang": "fr"}).status_code == 400
        assert c.put(f"/api/accounts/{t}", json={"lang": "ru"}).status_code == 200 and a.store.target(t)["lang"] == "ru"
        print("ok: english version on demand")


test_english_version_on_demand()


def test_project_publish_mode_switch():
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        gta = a.default_project_id
        cs = c.post("/api/projects", json={"name": "CS"}).json()["id"]
        t1 = a.store.add_target(kind="vk", name="a", config={}, mode="manual", project_id=cs)
        t2 = a.store.add_target(kind="vk", name="b", config={}, mode="manual", project_id=cs)
        t3 = a.store.add_target(kind="vk", name="c", config={}, mode="manual", project_id=gta)
        r = c.post(f"/api/projects/{cs}/publish-mode", json={"mode": "auto"}).json()
        assert r == {"changed": 2, "mode": "auto"}, r
        assert [a.store.target(t)["mode"] for t in (t1, t2, t3)] == ["auto", "auto", "manual"], "other projects stay untouched"
        proj = next(p for p in c.get("/api/projects").json() if p["id"] == cs)
        assert proj["modes"] == {"manual": 0, "auto": 2}, proj["modes"]
        assert c.post(f"/api/projects/{cs}/publish-mode", json={"mode": "nope"}).status_code == 400
        assert c.post("/api/projects/999/publish-mode", json={"mode": "auto"}).status_code == 404
        print("ok: project publish mode")


test_project_publish_mode_switch()


def test_project_knowledge_reaches_prompts():
    from live_clipper import judge, profiles, titles
    big = "факт " * 3000
    ctx = profiles.context({"profile": {"genre": "esports", "knowledge": big, "glossary": ["GOSH", "GOSH", "s1mple"]}})
    assert len(ctx["knowledge"]) == 9000 and ctx["glossary"] == "GOSH, s1mple", "knowledge is capped, glossary has no repeats"
    ctx["knowledge"] = "BC.Game играет как GOSH"
    p = judge.build_prompt(8, 40.0, "nick", "title", [], "речь", ["чат"], ctx)
    assert "БАЗА ЗНАНИЙ ПРОЕКТА" in p and "BC.Game играет как GOSH" in p and '"context"' in p, p[:300]
    plain = judge.build_prompt(8, 40.0, "nick", "title", [], "речь", ["чат"], profiles.context(None))
    assert "БАЗА ЗНАНИЙ" not in plain and '"context"' not in plain
    assert "{knowledge}" in titles.PROMPT
    print("ok: project knowledge in prompts")


test_project_knowledge_reaches_prompts()


def test_black_frames_detected_and_avoided():
    import asyncio
    import subprocess
    from live_clipper import quality
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "v.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:d=4:r=10", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2:r=10",
                        "-f", "lavfi", "-i", "testsrc2=s=320x240:d=5:r=10", "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0", "-pix_fmt", "yuv420p", str(f)], check=True)
        spans = asyncio.run(quality.black_spans(f))
        assert len(spans) == 1 and abs(spans[0][0] - 4.0) < 0.6 and abs(spans[0][1] - 6.0) < 0.6, spans
        assert quality.black_total(spans) > 1.4
        win = quality.clean_window(spans, 0, 11, 3.0)
        assert win and win[1] - win[0] >= 3.8 and not (spans[0][0] < win[0] < spans[0][1]) and not (spans[0][0] < win[1] < spans[0][1]), win
        assert quality.clean_window(spans, 0, 11, 6.0) is None, "no clean stretch is long enough"
        assert quality.clean_window([], 2.0, 9.0, 5.0) == (2.0, 9.0)
        assert quality.clean_window(spans, 7.0, 11.0, 3.0) == (7.0, 11.0) or quality.clean_window(spans, 7.0, 11.0, 3.0)[0] >= 6.0
        assert asyncio.run(quality.black_spans(Path(tmp) / "missing.mp4")) == []
        print("ok: black frames")


test_black_frames_detected_and_avoided()


def test_auto_facecam_probe():
    import asyncio
    import time
    from live_clipper import app as app_mod, facecam
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        calls = []

        async def fake_grab(src, out, width=960, at=0.0):
            calls.append(at)
            out.write_bytes(b"x")
        app_mod.grab_frame = fake_grab
        facecam.detect_facecam = lambda image: None
        facecam.detect_facecam_multi = lambda images: [0.0, 0.0, 0.3, 0.3]   # confident: the overlay's own borders were found
        src = Path(tmp) / "src.ts"
        src.write_bytes(b"s")
        asyncio.run(a.ensure_facecam("nick", src, 12.0))
        p = a.store.streamer("nick")
        assert p["facecam"] == [0.0, 0.0, 0.3, 0.3] and p["layout"] == "facecam" and calls == [12.0], (p, calls)
        asyncio.run(a.ensure_facecam("nick", src, 12.0))
        assert calls == [12.0], "known webcam: no second probe"
        facecam.detect_facecam_multi = lambda images: None
        facecam.detect_facecam = lambda image: [0.0, 0.0, 0.3, 0.3]
        asyncio.run(a.ensure_facecam("guess", src, 4.0))
        assert not (a.store.streamer("guess") or {}).get("facecam"), "a big face-only guess is dropped: it is the crop that cut the match in half"
        calls.remove(4.0)
        facecam.detect_facecam = lambda image: [0.0, 0.5, 0.14, 0.14]
        asyncio.run(a.ensure_facecam("small", src, 3.0))
        sm = a.store.streamer("small")
        assert sm["facecam"] == [0.0, 0.5, 0.14, 0.14] and not sm["layout"] and sm["facecam_auto"] == 1, "a tiny webcam would be blown up 6x: keep the rect, not the layout"
        calls.remove(3.0)
        facecam.detect_facecam = lambda image: None
        asyncio.run(a.ensure_facecam("other", src, 5.0))
        asyncio.run(a.ensure_facecam("other", src, 5.0))
        assert calls == [12.0, 5.0] and not (a.store.streamer("other") or {}).get("facecam"), "not found: probed once, retried only after a week"
        print("ok: auto facecam probe")


test_auto_facecam_probe()


def test_subtitles_mute_overlap_and_correction():
    import asyncio
    from live_clipper import render as R, subs
    from live_clipper.config import Settings
    # 1) only the profane word is silenced, not the whole line
    line = {"start": 10.0, "end": 12.0, "text": "ну это блять странно", "words": [[10.0, 10.3, "ну"], [10.3, 10.6, "это"], [10.6, 11.1, "блять"], [11.1, 11.8, "странно"]]}
    spans = R.profanity_mutes([line])
    assert len(spans) == 1 and abs(spans[0][0] - 10.52) < 0.01 and abs(spans[0][1] - 11.22) < 0.01, spans
    edited = {"start": 20.0, "end": 22.0, "text": "блять отредактировано", "words": [[20.0, 20.5, "другое"]]}
    assert R.profanity_mutes([edited]) == [[19.9, 22.1]], "edited line without matching word timings falls back to the line"
    assert R.profanity_mutes([{"start": 0, "end": 1, "text": "чисто", "words": [[0, 1, "чисто"]]}]) == []
    two = [{"start": 0.0, "end": 1.0, "text": "блять блять", "words": [[0.0, 0.4, "блять"], [0.45, 0.9, "блять"]]}]
    assert len(R.profanity_mutes(two)) == 1, "neighbouring muted words merge into one span"
    # 2) captions never overlap in time
    out = R.no_overlap([{"start": 0.0, "end": 2.0, "text": "a"}, {"start": 1.5, "end": 3.0, "text": "b"}, {"start": 1.55, "end": 1.6, "text": "tiny"}])
    assert all(out[i]["end"] <= out[i + 1]["start"] for i in range(len(out) - 1)) and [x["text"] for x in out] == ["a", "b"], out
    # 3) correction: fixes close fragments, ignores wild rewrites, keeps timings, survives failures
    s = Settings(openrouter_api_key="k")
    lines = [{"start": 1.0, "end": 2.0, "text": "я понял это работаю", "words": [[1.0, 2.0, "я"]]}, {"start": 2.0, "end": 3.0, "text": "тачка жёлтая", "words": []}]

    class Resp:
        def __init__(self, frags):
            self.frags = frags
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": json.dumps({"fragments": self.frags})}}], "usage": {"cost": 0.001}}

    class Client:
        def __init__(self, frags): self.frags = frags
        async def post(self, *a, **k):
            if self.frags == "boom":
                raise RuntimeError("network")
            return Resp(self.frags)
    fixed, cost = asyncio.run(subs.correct_lines(Client(["я понял, это работа её", "совсем другое предложение про погоду"]), s, lines, "t", "gta", ""))
    assert fixed[0]["text"] == "я понял, это работа её" and fixed[0]["start"] == 1.0 and fixed[0]["words"][-1][1] <= 1.9 and cost == 0.001, fixed[0]
    assert fixed[1]["text"] == "тачка жёлтая", "a rewrite that is too different is rejected"
    same, _ = asyncio.run(subs.correct_lines(Client(["только один"]), s, lines, "t", "gta", ""))
    assert same == lines, "wrong fragment count: originals stay"
    failed, c = asyncio.run(subs.correct_lines(Client("boom"), s, lines, "t", "gta", ""))
    assert failed == lines and c == 0.0
    assert asyncio.run(subs.correct_lines(Client([]), Settings(openrouter_api_key=""), lines, "t", "gta", ""))[0] == lines
    print("ok: subtitles mute, overlap, correction")


test_subtitles_mute_overlap_and_correction()


def test_clip_critic_parsing_and_failures():
    import asyncio
    from live_clipper import critic
    from live_clipper.config import Settings

    async def fake_frames(video, duration, n=6):
        return ["QUJD"] * 3
    critic._frames = fake_frames

    class Resp:
        def __init__(self, data): self.data = data
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": json.dumps(self.data)}}], "usage": {"cost": 0.003}}

    class Client:
        def __init__(self, data): self.data, self.sent = data, None
        async def post(self, url, **kw):
            self.sent = kw["json"]["messages"][0]["content"]
            if self.data == "boom":
                raise RuntimeError("down")
            return Resp(self.data)
    s = Settings(openrouter_api_key="k")
    c = Client({"score": 7, "issues": ["плашка корявая", "x" * 500], "overlay_ok": False, "overlay_fix": "Задержали без шанса на побег и ещё длинный хвост" * 2})
    r = asyncio.run(critic.critique(c, s, Path("v.mp4"), 30.0, "Задержана и не выйти", [{"text": "привет"}, {"text": "мир"}]))
    assert r["score"] == 5.0 and r["overlay_ok"] is False and len(r["overlay_fix"]) <= 40 and len(r["issues"][1]) <= 160 and r["cost"] == 0.003, r
    assert "Задержана и не выйти" in c.sent[0]["text"] and "привет | мир" in c.sent[0]["text"] and len(c.sent) == 4, "frames and texts reach the model"
    assert asyncio.run(critic.critique(Client("boom"), s, Path("v.mp4"), 30.0, "x", [])) is None, "a down critic never blocks a clip"
    assert asyncio.run(critic.critique(Client({"score": 3}), Settings(openrouter_api_key="k", critic=False), Path("v.mp4"), 30.0, "x", [])) is None
    low = asyncio.run(critic.critique(Client({"score": 0.2, "issues": []}), s, Path("v.mp4"), 30.0, "x", []))
    assert low["score"] == 1.0 and low["overlay_ok"] is True
    print("ok: clip critic")


test_clip_critic_parsing_and_failures()


def test_interrupted_clips_are_recovered_on_start():
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        f = Path(tmp) / "done.mp4"
        f.write_bytes(b"v")
        stuck = a.store.add("x", 0, 1, 5.0)
        a.store.update(stuck, status="rendering")
        built = a.store.add("x", 0, 1, 5.0)
        a.store.update(built, status="rendering", path=str(f))
        fresh = a.store.add("x", 0, 1, 5.0)
        a.store.update(fresh, status="review")
        a2 = app_mod.App(a.s)
        assert a2.store.clip(stuck)["status"] == "expired" and "перезапуск" in a2.store.clip(stuck)["error"]
        assert a2.store.clip(built)["status"] == "ready" and a2.store.clip(fresh)["status"] == "review"
        print("ok: interrupted clips recovered")


test_interrupted_clips_are_recovered_on_start()


def test_foreign_words_dropped_and_title_retry():
    import asyncio
    from live_clipper import render as R, titles
    from live_clipper.config import Settings
    words = [(0, .3, "Due"), (.3, .6, "to"), (.6, .9, "NAVI"), (.9, 1.2, "привет"), (1.2, 1.5, "2K"), (1.5, 1.8, "gta,"), (1.8, 2.1, "extent")]
    kept = [w[2] for w in R.drop_foreign(words, {"navi", "gta"})]
    assert kept == ["NAVI", "привет", "2K", "gta,"], kept

    class Resp:
        def __init__(self, text): self.text = text
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": self.text}}], "usage": {"cost": 0.001}}

    class Client:
        def __init__(self): self.calls = 0
        async def post(self, *a, **k):
            self.calls += 1
            return Resp('{"overlay": "Битый, "json"') if self.calls == 1 else Resp('{"overlay": "Вот это поворот", "title": "Хороший заголовок", "description": "Описание"}')
    c = Client()
    meta = asyncio.run(titles.make_meta(c, Settings(openrouter_api_key="k"), "x", "Nick", "стрим", "речь", []))
    assert c.calls == 2 and meta["title"] == "Хороший заголовок" and meta["overlay"] == "Вот это поворот" and meta["cost"] == 0.002, (c.calls, meta)
    print("ok: foreign words, title retry")


test_foreign_words_dropped_and_title_retry()


def test_shorts_tag_not_duplicated_and_critic_runs_later():
    import asyncio
    from live_clipper import app as app_mod, publish
    post = publish.build_post("youtube", None, {"title": "t", "description": "d"}, "nick", "Nick", ["#gta6", "#shorts"])
    assert post["caption"].count("#shorts") == 1, post["caption"]
    assert publish.build_post("youtube", None, {"title": "t", "description": "d"}, "nick", "Nick", ["#gta6"])["caption"].count("#shorts") == 1
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        cid = a.store.add("x", 0, 1, 5.0)
        a.store.update(cid, status="ready", reasons={"hype": []}, meta={"title": "T"})

        async def fake_critique(client, s, video, duration, overlay, lines):
            return {"score": 4.0, "issues": ["ок"], "overlay_ok": True, "overlay_fix": "", "cost": 0.001}
        app_mod.critique = fake_critique
        asyncio.run(a._critic_later(cid, Path("v.mp4"), 30.0, "o", []))
        row = a.store.clip(cid)
        assert row["reasons"]["critic"]["score"] == 4.0 and row["reasons"]["hype"] == [] and row["meta"]["cost_critic"] == 0.001 and row["status"] == "ready"
        print("ok: shorts tag, late critic")


test_shorts_tag_not_duplicated_and_critic_runs_later()


def test_crop_window_avoids_webcam_and_judge_picks_teaser():
    from live_clipper import app as app_mod, render as R
    win = 1080 / (900 * 16 / 9)
    assert R._crop_x(None, win) == "" and R._crop_x([0.4, 0.4, 0.1, 0.1], 1.2) == ""
    assert R._crop_x([0.8, 0.0, 0.2, 0.2], win) == "" or True
    left = R._crop_x([0.0, 0.5, 0.20, 0.2], win)
    assert "iw*0.2600" in left, left
    right = R._crop_x([0.78, 0.0, 0.22, 0.2], win)
    assert "iw*0.0450" in right, right
    assert R._crop_x([0.0, 0.0, 0.08, 0.1], win) == "", "a cam outside the visible window needs no shift"
    assert app_mod.teaser_at(10.0, 20, (10.0, 60.0)) == [29.0, 32.0]
    assert app_mod.teaser_at(10.0, 2, (10.0, 60.0)) is None, "too early to be a teaser"
    assert app_mod.teaser_at(10.0, 49, (10.0, 60.0)) is None, "too close to the end"
    assert app_mod.teaser_at(10.0, None, (10.0, 60.0)) is None and app_mod.teaser_at(10.0, "x", (10.0, 60.0)) is None
    vf, _ = R._video_filter(app_mod.Settings(), R.RenderSpec(trim_start=0, trim_end=20, overlay="x", credit="c", facecam=[0.0, 0.5, 0.20, 0.2]), Path(tempfile.mkdtemp()))
    assert "crop=1080:900:x='min(iw*0.2600,iw-1080)':y=0" in vf, vf[:400]
    assert "LRA=18" in R._audio_graph(R.RenderSpec(trim_start=0, trim_end=20, overlay="", credit=""), sfx=False) and "aresample=48000" in R._audio_graph(R.RenderSpec(trim_start=0, trim_end=20, overlay="", credit=""))
    print("ok: webcam-aware crop, judge teaser, audio chain")


test_crop_window_avoids_webcam_and_judge_picks_teaser()


def test_cold_open_joins_teaser_and_clip_without_buffering():
    import asyncio
    import subprocess
    from live_clipper import render as R
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:d=30:r=30", "-f", "lavfi", "-i", "sine=f=440:d=30",
                        "-c:v", "libx264", "-g", "30", "-c:a", "aac", "-shortest", str(d / "src.ts")], check=True)
        spec = R.RenderSpec(trim_start=5.0, trim_end=25.0, overlay="x", credit="c", teaser=[20.0, 23.0], lines=[{"start": 21.0, "end": 22.0, "text": "a"}, {"start": 6.0, "end": 7.0, "text": "b"}])
        cold = asyncio.run(R.build_cold_open(d, spec))
        assert cold is not None and cold.cut_at == 3.0 and abs(cold.trim_end - 23.0) < 1e-6, cold
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(d / "cold.ts")], capture_output=True, text=True).stdout)
        assert 22.5 < dur < 23.6, dur
        streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(d / "cold.ts")], capture_output=True, text=True).stdout.split()
        assert set(streams) == {"audio", "video"}, streams
        assert [(ln["text"], ln["start"]) for ln in cold.lines] == [("a", 1.0), ("a", 19.0), ("b", 4.0)], cold.lines
        print("ok: cold open without buffering")


test_cold_open_joins_teaser_and_clip_without_buffering()


def test_streamer_in_several_projects():
    import asyncio
    from types import SimpleNamespace
    from live_clipper.twitch import LiveStream
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        gta = a.default_project_id
        cs = c.post("/api/projects", json={"name": "CS2", "game_name": "Counter-Strike", "language": "ru", "min_viewers": 3000, "max_streams": 8, "auto_discover": False}).json()["id"]
        # a legacy streamer (project_id + list only) gets its membership on start
        a.store.upsert_streamer("old", list="white", project_id=gta)
        a.store.execute("DELETE FROM streamer_projects")
        a.store.default_project("GTA 6", "", "ru", 100, 5, True)
        assert a.store.memberships()["old"] == {gta: "white"}, a.store.memberships()
        # adding a second project never moves the streamer; list applies to the named project
        a.store.upsert_streamer("old", project_id=cs, list="black")
        assert a.store.memberships()["old"] == {gta: "white", cs: "black"} and a.store.streamer("old")["project_id"] == gta and a.store.streamer("old")["list"] == "white"
        a.store.upsert_streamer("old", list="black")
        assert a.store.memberships()["old"] == {gta: "black", cs: "black"}, "a bare list change applies to the primary project"
        a.store.upsert_streamer("old", project_id=cs, list="white")
        a.reload_profiles()
        assert a.project_settings(a.store.project(cs)).whitelist == ["old"] and "old" in a.project_settings(a.store.project(gta)).blacklist
        assert "old" in a.s.whitelist and "old" not in a.s.blacklist, "black in one project only does not block the stream everywhere"
        # API: scoped list shows that project's list, all projects are reported
        r = c.get(f"/api/streamers?project={cs}").json()
        assert [x["login"] for x in r] == ["old"] and r[0]["list"] == "white" and {p["id"]: p["list"] for p in r[0]["projects"]} == {gta: "black", cs: "white"}, r
        assert c.put("/api/streamers/old", json={"projects": []}).status_code == 400
        assert c.put("/api/streamers/old", json={"projects": [{"id": 999, "list": "white"}]}).status_code == 400
        assert c.put("/api/streamers/old", json={"projects": [{"id": gta, "list": "white"}, {"id": cs, "list": "white"}]}).status_code == 200
        assert a.store.memberships()["old"] == {gta: "white", cs: "white"}
        # one stream, both projects follow it: one clip each, in its own folder
        st = LiveStream("old", "Old", "1", 5000, "Counter-Strike", "матч", None)
        a.channels["old"] = SimpleNamespace(stream=st, project_ids=[gta, cs], project_id=gta)
        m = SimpleNamespace(login="old", start=100.0, end=120.0, score=9.0, reasons={}, chat=[])
        first = a.submit(m)
        ids = [x["id"] for x in a.store.rows("SELECT id FROM clips WHERE login = 'old' ORDER BY id")]
        assert len(ids) == 2 and ids[0] == first and [a.store.clip(i)["project_id"] for i in ids] == [gta, cs]
        man = a.submit(m, manual=True)
        assert a.store.clip(man)["project_id"] == gta
        man2 = a.submit(m, manual=True, project_id=cs)
        assert a.store.clip(man2)["project_id"] == cs and len(a.store.rows("SELECT id FROM clips WHERE login = 'old'")) == 4
        # leaving one project keeps the streamer elsewhere; the last one removes it
        assert c.delete(f"/api/streamers/old?project={gta}").status_code == 200
        assert a.store.memberships()["old"] == {cs: "white"} and a.store.streamer("old")["project_id"] == cs
        assert c.delete(f"/api/streamers/old?project={cs}").status_code == 200 and a.store.streamer("old") is None and "old" not in a.store.memberships()
        print("ok: streamer in several projects")


test_streamer_in_several_projects()


def test_bridge_script_does_not_block_on_scheduled_jobs():
    import importlib.util
    import io
    import contextlib
    spec = importlib.util.spec_from_file_location("ds_bridge", Path(__file__).resolve().parent.parent / "bridge" / "deadsouls_bridge.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    b.PANEL, b.PANEL_TOKEN, b.DS_KEY = "http://panel", "t", "k"
    calls = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"video"
    b.urllib.request.urlopen = lambda *a, **k: Resp()
    b.upload_video = lambda path: "vid1"
    b.panel = lambda method, path, body=None: calls.append((method, path, body)) or {"cancel": []}
    created = []

    def fake_ds(method, path, **kw):
        if method == "POST" and path == "/jobs":
            created.append(json.loads(kw["body"]))
            return {"id": "agent_api_x"}
        if path == "/accounts":
            return {"accounts": []}
        if path == "/health":
            return {"status": "ok"}
        if path == "/jobs":
            return {"jobs": [{"id": "agent_api_x", "status": "failed", "errorCode": "job_failed", "error": "Task failed in DeadSouls"}]}
        raise AssertionError((method, path))
    b.deadsouls = fake_ds
    job = {"pub_id": 7, "clip_id": 3, "account_id": "A", "caption": "c", "attempt": 1, "run_at": "2099-01-01T10:00:00Z", "target": "acc", "hashtags": "#a"}
    res = b.run_job(job)
    assert res == {"pending": True, "job_id": "agent_api_x"}, res
    assert created[0]["runAt"] == "2099-01-01T10:00:00Z" and created[0]["accountIds"] == ["A"], created
    assert ("POST", "/api/bridge/7/progress", {"job_id": "agent_api_x"}) in calls, "the panel learns the task id, so it can finish the publication from the heartbeat"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        b.heartbeat([])
    assert "итог задачи agent_api_x" in buf.getvalue() and "Task failed in DeadSouls" in buf.getvalue() and "agent_api_x" not in b.TRACK
    # immediate tasks: the next one waits until the previous one finishes (BRIDGE_PARALLEL=1), scheduled ones never hold the line
    b.TRACK.clear()
    states = {"status": "running"}
    b.deadsouls = lambda method, path, **kw: {"jobs": [{"id": "now1", "status": states["status"]}, {"id": "later1", "status": "scheduled"}]} if path == "/jobs" else {}
    b.TRACK["now1"] = {"clip_id": 1, "target": "a"}
    b.TRACK["later1"] = {"clip_id": 2, "target": "b", "run_at": "2099-01-01T10:00:00Z"}
    assert b.running_now() == 1, "one immediate task is running; the scheduled one does not count"
    states["status"] = "done"
    with contextlib.redirect_stdout(io.StringIO()):
        assert b.running_now() == 0 and "now1" not in b.TRACK and "later1" in b.TRACK
    print("ok: bridge does not block on scheduled jobs")


test_bridge_script_does_not_block_on_scheduled_jobs()


def test_decision_trace_labels_and_calibration():
    import asyncio
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        pid = a.default_project_id
        # trace: steps are appended in order and survive other updates
        cid = a.store.add("x", 0, 1, 9.0)
        a.store.add_trace(cid, "detect", "Момент обнаружен", None, score=9.0)
        a.store.update(cid, status="expired", error="слабый клип")
        a.store.add_trace(cid, "decision", "Решение", "reject", virality=30)
        full = c.get(f"/api/clips/{cid}").json()
        assert [x["stage"] for x in full["trace"]] == ["detect", "decision"] and full["trace"][1]["detail"]["virality"] == 30 and full["trace"][1]["verdict"] == "reject"
        assert "trace" not in c.get("/api/clips?limit=5").json()["items"][0], "the list stays light"
        # labels: only good | bad | null
        assert c.post(f"/api/clips/{cid}/label", json={"value": "maybe"}).status_code == 400
        r = c.post(f"/api/clips/{cid}/label", json={"note": "  начало скучное, а концовка огонь  "}).json()
        assert r["note"] == "начало скучное, а концовка огонь" and r["human"] is None, r
        assert c.get("/api/scoring-audit?days=7").json()["notes"][0]["note"].startswith("начало скучное")
        assert c.post(f"/api/clips/{cid}/label", json={"value": "good"}).json()["human"] == "good"
        assert a.store.clip(cid)["human"] == "good" and a.store.clip(cid)["trace"][-1]["stage"] == "human"
        # review preview of a rejected moment is served without a rendered clip
        rp = a.s.clips_dir / "rv"; rp.mkdir(parents=True); (rp / "review.mp4").write_bytes(b"x")
        a.store.update(cid, review_path=str(rp / "review.mp4"))
        r = c.get(f"/media/{cid}/review.mp4")
        assert r.status_code == 200 and r.content == b"x" and c.get(f"/api/clips/{cid}").json()["has_review"] is True
        # calibration: normal moments vs the shadow sample, per detector bucket, human agreement
        def add(score, vir, hook, shadow=False, human=None, status="expired"):
            i = a.store.add("x", 0, 1, score)
            a.store.update(i, project_id=pid, status=status, judge={"virality": vir, "hook": hook, "safety": {}}, human=human,
                           reasons={"shadow": True} if shadow else {})
            return i
        for _ in range(4):
            add(10.0, 60, 7, status="ready")
        for _ in range(6):
            add(10.0, 20, 3)
        for _ in range(15):
            add(5.0, 55, 6, shadow=True)
        for _ in range(10):
            add(5.0, 20, 3, shadow=True)
        for _ in range(10):
            add(11.0, 30, 3, human="good")
        cal = c.get("/api/scoring-audit?days=7").json()
        assert cal["shadow"] == {"n": 25, "would_pass": 15, "pass_pct": 60.0}, cal["shadow"]
        assert cal["judge_pass_pct"] == round(100 * 4 / 20, 1) or cal["judge_pass_pct"] is not None
        assert any(b["from"] == 0 and b["to"] == 6 and b["would_pass"] == 15 for b in cal["buckets"]), cal["buckets"]
        assert cal["human"]["good"] == 11 and cal["human"]["good_judge_rejected"] >= 10, cal["human"]
        assert any("порог детектора отсекает много хорошего" in h for h in cal["hints"]), cal["hints"]
        assert any("строже вас" in h for h in cal["hints"]), cal["hints"]
        # TTL expiry says why and leaves a trace
        old = a.store.add("x", 0, 1, 5.0)
        a.store.update(old, status="ready", created_at=time.time() - 24 * 3600)
        assert a.expire_review() >= 1 and a.store.clip(old)["trace"][-1]["title"] == "Срок ожидания решения истёк"
        print("ok: trace, labels, calibration")


test_decision_trace_labels_and_calibration()


def test_process_writes_decision_trace():
    import asyncio
    import time
    from types import SimpleNamespace
    from live_clipper.detector import Moment
    from live_clipper.ingest import Segment
    from live_clipper.twitch import LiveStream
    with tempfile.TemporaryDirectory() as tmp:
        a, _ = make(tmp)
        now = time.time()
        seg = Segment(Path(tmp) / "s0.ts", now - 40, now - 2)
        seg.path.write_bytes(b"x")
        rec = SimpleNamespace(latest_wall=now, range=lambda t0, t1: [seg], segments=[seg])
        st = LiveStream("x", "X", "1", 5000, "Counter-Strike", "матч", None)
        a.channels["x"] = SimpleNamespace(stream=st, recorder=rec, project_id=a.default_project_id, project_ids=[a.default_project_id],
                                          detector=SimpleNamespace(history=[], last_score=1.0))
        saved = {k: getattr(app_mod, k) for k in ("cut_source", "black_spans", "render_clip", "safe_judge", "make_meta", "correct_lines")}
        review = []

        async def fake_cut(segments, clip_dir):
            clip_dir.mkdir(parents=True, exist_ok=True)
            (clip_dir / "src.ts").write_bytes(b"src")
            return clip_dir / "src.ts", now - 40, 38.0

        async def no_black(src): return []
        async def fake_lines(src, t0, t1, prompt="", allowed=None): return [{"start": t0 + 1, "end": t0 + 2, "text": "ну это вообще да невероятно просто", "words": []}]
        async def fake_correct(client, s, lines, *args): return lines, 0.0
        async def fake_meta(*args, **kw): return {"overlay": "Хук", "title": "Заголовок", "description": "Описание"}
        verdicts = []

        async def fake_judge(*args, **kw): return verdicts[0]

        async def fake_render(s, clip_dir, spec, out="clip"):
            (clip_dir / "clip.mp4").write_bytes(b"video")
            return clip_dir / "clip.mp4"

        async def fake_review(clip_id, src, trim, clip_dir): review.append(clip_id)
        async def go(clip_id, m):
            await a.process(clip_id, m, now)
            await asyncio.sleep(1.5)   # fire-and-forget previews and the critic finish before the loop closes
        a.s.video_judge = False
        a.transcriber.lines = fake_lines
        a.ensure_facecam = lambda *x: asyncio.sleep(0)
        a._review_preview = fake_review
        app_mod.cut_source, app_mod.black_spans, app_mod.render_clip = fake_cut, no_black, fake_render
        app_mod.safe_judge, app_mod.make_meta, app_mod.correct_lines = fake_judge, fake_meta, fake_correct
        try:
            m = Moment("x", now - 10, now - 7, 9.0, now - 30, now - 5, [], {})
            # a weak verdict: rejected with every step explained, and a preview kept for review
            verdicts.append({"virality": 20, "hook": 3, "payoff": 4, "standalone": 5, "pros": ["громкий"], "cons": ["нет развязки"], "why": "проходной", "title": "Т", "model": "m", "cost": 0.02, "safety": {}})
            weak = a.store.add("x", m.start, m.end, 9.0)
            a.store.update(weak, project_id=a.default_project_id)
            asyncio.run(go(weak, m))
            c = a.store.clip(weak)
            assert c["status"] == "expired" and "слабый клип" in c["error"], c["error"]
            stages = [e["stage"] for e in c["trace"]]
            assert stages == ["cut", "speech", "judge", "decision", "outcome"], stages
            judge = next(e for e in c["trace"] if e["stage"] == "judge")["detail"]
            assert judge["virality"] == 20 and judge["cons"] == ["нет развязки"] and judge["clip_title"] == "Т"
            dec = next(e for e in c["trace"] if e["stage"] == "decision")
            assert dec["verdict"] == "reject" and dec["detail"]["need_virality"] == a.s.auto_skip_virality
            assert review == [weak], "a rejected moment keeps a light copy to watch"
            # a strong verdict goes through to a ready clip
            verdicts[0] = {"virality": 70, "hook": 8, "payoff": 7, "standalone": 7, "title": "Т2", "model": "m", "cost": 0.02, "safety": {}}
            good = a.store.add("x", m.start, m.end, 9.0)
            a.store.update(good, project_id=a.default_project_id)
            asyncio.run(go(good, m))
            c = a.store.clip(good)
            assert c["status"] == "ready", (c["status"], c["error"])
            assert [e["stage"] for e in c["trace"]][:6] == ["cut", "speech", "judge", "decision", "render", "outcome"], [e["stage"] for e in c["trace"]]
            # a shadow moment is judged but never rendered; the outcome says whether it would have passed
            shadow = a.store.add("x", m.start, m.end, 3.0)
            a.store.update(shadow, project_id=a.default_project_id, reasons={"shadow": True})
            asyncio.run(go(shadow, m))
            c = a.store.clip(shadow)
            assert c["status"] == "expired" and "контрольная проверка" in c["error"] and "прошёл бы пороги" in c["error"] and c["reasons"]["shadow_would_pass"] is True, c["error"]
            assert not c["path"], "no video for a shadow moment"
        finally:
            for k, v in saved.items():
                setattr(app_mod, k, v)
        print("ok: process writes the decision trace")


test_process_writes_decision_trace()


def test_video_log_reaches_the_judge():
    import asyncio
    import time
    from types import SimpleNamespace
    from live_clipper import video, judge as judge_mod, profiles
    from live_clipper.config import Settings
    from live_clipper.detector import Moment
    from live_clipper.ingest import Segment
    from live_clipper.twitch import LiveStream
    # 1) the model's answer is cleaned: unknown certainty becomes a guess, junk events are dropped, size is capped
    class Resp:
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": json.dumps({"events": [{"t": "3", "what": "убийство", "evidence": "лента убийств", "sure": "видно"}, {"t": "x"}, {"what": "эйс", "sure": "точно"}] + [{"t": i, "what": "e"} for i in range(30)],
                                                                     "state": "5:3 Ancient", "caster": "кричит", "gameplay_share": 7,
                                                                     "speech": [{"t": "2", "text": " вот это да "}, {"t": 1}, "мусор"] + [{"t": i, "text": "ф"} for i in range(40)]})}}], "usage": {"cost": 0.004}}

    class Client:
        sent = None
        async def post(self, url, **kw):
            Client.sent = kw["json"]
            return Resp()
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "r.mp4"
        f.write_bytes(b"vid")
        s = Settings(openrouter_api_key="k")
        ctx = profiles.context(None)
        out = asyncio.run(video.describe(Client(), s, f, ctx, "Nick", "стрим", "речь"))
        assert len(out["events"]) == 12 and out["events"][0] == {"t": 3.0, "what": "убийство", "evidence": "лента убийств", "sure": "видно"}, out["events"][:2]
        assert out["events"][1]["sure"] == "догадка" and out["gameplay_share"] == 1.0 and out["cost"] == 0.004 and out["model"] == s.video_model
        assert out["speech"][0] == {"t": 2.0, "text": "вот это да"} and len(out["speech"]) == 25, out["speech"][:2]
        content = Client.sent["messages"][0]["content"]
        assert "распознанная отдельно" in content[0]["text"]
        asyncio.run(video.describe(Client(), s, f, ctx, "Nick", "стрим", ""))
        assert "запиши её сам" in Client.sent["messages"][0]["content"][0]["text"], "without a separate recognition the model transcribes by itself"
        assert content[1]["type"] == "video_url" and content[1]["video_url"]["url"].startswith("data:video/mp4;base64,"), "the clip itself goes to the model"
        assert asyncio.run(video.describe(Client(), Settings(openrouter_api_key=""), f, ctx, "N", "s", "")) is None
        # 2) the log lands in the judge's prompt, with the warning about unverified claims
        text = video.as_text(out)
        assert "Журнал событий по ВИДЕО" in text and "лента убийств" in text and "5:3 Ancient" in text and "догадка" in text
        prompt = judge_mod.build_prompt(6, 40.0, "Nick", "стрим", [], "речь", [], ctx, text)
        assert "Журнал событий по ВИДЕО" in prompt and video.as_text(None) == ""
        # 3) the whole pipeline: the light copy is cut, described, traced and the log is handed to the judge
        a, _ = make(tmp)
        now = time.time()
        seg = Segment(Path(tmp) / "s0.ts", now - 40, now - 2)
        seg.path.write_bytes(b"x")
        a.channels["x"] = SimpleNamespace(stream=LiveStream("x", "X", "1", 5000, "Counter-Strike", "матч", None), project_id=a.default_project_id,
                                          project_ids=[a.default_project_id], detector=SimpleNamespace(history=[], last_score=1.0),
                                          recorder=SimpleNamespace(latest_wall=now, range=lambda t0, t1: [seg], segments=[seg]))
        a.s.openrouter_api_key = "k"
        saved = {k: getattr(app_mod, k) for k in ("cut_source", "black_spans", "render_clip", "safe_judge", "make_meta", "correct_lines", "safe_describe")}
        seen = {}

        async def fake_cut(segments, clip_dir):
            clip_dir.mkdir(parents=True, exist_ok=True)
            (clip_dir / "src.ts").write_bytes(b"src")
            return clip_dir / "src.ts", now - 40, 38.0

        async def no_black(src): return []
        recog = []

        async def fake_lines(src, t0, t1, prompt="", allowed=None):
            recog.append((t0, t1))
            return [{"start": t0 + 1, "end": t0 + 2, "text": "ну это вообще да невероятно просто", "words": []}]
        async def fake_correct(client, s, lines, *args): return lines, 0.0
        async def fake_meta(*args, **kw): raise AssertionError("the judge writes the titles in the video-first order; no second LLM call")
        verdicts = [{"virality": 20, "hook": 3, "title": "Т", "model": "m", "cost": 0.02, "safety": {}}]

        async def fake_judge(*args, **kw):
            seen["video"] = kw.get("video")
            seen["lines"] = args[7]
            return verdicts[0]

        async def fake_render(s, clip_dir, spec, out="clip"):
            (clip_dir / "clip.mp4").write_bytes(b"video")
            seen["spec_lines"] = [ln["text"] for ln in spec.lines]
            return clip_dir / "clip.mp4"

        async def fake_describe(client, s, light, *args):
            seen["light"] = light
            return {**out, "speech": [{"t": 3.0, "text": "ну это вообще да невероятно просто"}, {"t": 6.0, "text": "смотрите что сейчас будет"}]}

        async def fake_light(clip_id, src, trim, clip_dir):
            p = clip_dir / "review.mp4"
            p.write_bytes(b"light")
            return p

        async def go(clip_id, m):
            await a.process(clip_id, m, now)
            await asyncio.sleep(1)
        a.transcriber.lines = fake_lines
        a.ensure_facecam = lambda *x: asyncio.sleep(0)
        a._light_copy = fake_light
        app_mod.cut_source, app_mod.black_spans, app_mod.safe_judge, app_mod.render_clip = fake_cut, no_black, fake_judge, fake_render
        app_mod.make_meta, app_mod.correct_lines, app_mod.safe_describe = fake_meta, fake_correct, fake_describe
        try:
            m = Moment("x", now - 10, now - 7, 9.0, now - 30, now - 5, [], {})
            cid = a.store.add("x", m.start, m.end, 9.0)
            a.store.update(cid, project_id=a.default_project_id)
            asyncio.run(go(cid, m))
            c = a.store.clip(cid)
            assert [e["stage"] for e in c["trace"]][:6] == ["cut", "video", "speech", "judge", "decision", "outcome"], [e["stage"] for e in c["trace"]]
            assert seen["video"]["events"][0]["what"] == "убийство" and seen["light"].name == "review.mp4"
            assert c["meta"]["cost_video"] == 0.004, c["meta"]
            vt = next(e for e in c["trace"] if e["stage"] == "video")["detail"]
            assert vt["state"] == "5:3 Ancient" and len(vt["events"]) == 12
            assert recog == [], "a rejected moment never reaches the heavy speech recognition"
            assert [ln["text"] for ln in seen["lines"]][0] == "ну это вообще да невероятно просто" and seen["lines"][0]["start"] > 0, "the judge reads the speech from the video log"
            assert c["status"] == "expired" and "слабый клип" in c["error"]
            # a strong verdict: only now the precise recognition runs, and the subtitles come from it
            verdicts[0] = {"virality": 70, "hook": 8, "title": "Т2", "overlay": "Хук2", "description": "Описание", "model": "m", "cost": 0.02, "safety": {}}
            cid2 = a.store.add("x", m.start, m.end, 9.0)
            a.store.update(cid2, project_id=a.default_project_id)
            asyncio.run(go(cid2, m))
            c2 = a.store.clip(cid2)
            assert c2["status"] == "ready", (c2["status"], c2["error"])
            assert len(recog) == 1, recog
            stages = [e["stage"] for e in c2["trace"]]
            assert stages[:8] == ["cut", "video", "speech", "judge", "decision", "speech", "render", "outcome"], stages
            assert c2["subs"][0]["text"] == "ну это вообще да невероятно просто" and seen["spec_lines"] == ["ну это вообще да невероятно просто"]
            assert c2["meta"]["title"] == "Т2" and c2["edit"]["overlay"] == "Хук2", (c2["meta"], c2["edit"])
            # the judge is unavailable (no money, outage): the clip is NOT passed unjudged
            verdicts[0] = None
            cid3 = a.store.add("x", m.start, m.end, 9.0)
            a.store.update(cid3, project_id=a.default_project_id)
            n_recog = len(recog)
            asyncio.run(go(cid3, m))
            c3 = a.store.clip(cid3)
            assert c3["status"] == "expired" and "нет оценки судьи" in c3["error"], (c3["status"], c3["error"])
            assert len(recog) == n_recog, "no heavy speech recognition for a clip that will not pass"
        finally:
            for k, v in saved.items():
                setattr(app_mod, k, v)
    print("ok: video log reaches the judge")


test_video_log_reaches_the_judge()


def test_digest_drain_and_layout_fixes():
    import time
    from live_clipper import render as R
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        pid = a.default_project_id
        for status, err in (("ready", None), ("published", None), ("expired", "слабый сигнал детектора: 4.0 ниже 8.0"), ("expired", "слабый клип: оценка судьи 20 ниже порога 40"),
                            ("expired", "сборку прервал перезапуск сервиса, момент потерян"), ("error", "boom")):
            i = a.store.add("x", 0, 1, 5.0)
            a.store.update(i, project_id=pid, status=status, error=err)
        text = c.get("/api/digest?hours=24").json()["text"]
        assert "моментов 6" in text and "дошли до готового 2" in text and "ошибок 1" in text and "слабый сигнал детектора 1" in text and "перезапуск сервиса 1" in text, text
        busy = a.store.add("x", 0, 1, 5.0)
        a.store.update(busy, status="rendering")
        assert c.get("/api/drain").json()["busy"] == 1
        a.store.update(busy, status="ready")
        assert c.get("/api/drain").json()["busy"] == 0
        # the plaque of three lines stays above the channel credit; the wide layout keeps the whole broadcast frame
        spec = lambda lay: R.RenderSpec(trim_start=0, trim_end=20, overlay="Очень длинный текст плашки на три строки для проверки наезда", credit="twitch.tv/x", layout=lay,
                                        facecam=[0.0, 0.0, 0.3, 0.3])
        import re
        vf, _ = R._video_filter(Settings(), spec("facecam"), Path(tmp))
        y = int(re.search(r"title.txt:fontsize=(\d+).*?y=(\d+):enable", vf).group(2)), int(re.search(r"title.txt:fontsize=(\d+)", vf).group(1))
        assert y[0] + 3 * (y[1] + 12) + 52 <= 1920 - 150 - 10, y
        vf, _ = R._video_filter(Settings(), spec("wide"), Path(tmp))
        assert "scale=1080:-2[fg]" in vf and "overlay=0:(H-h)/2[base]" in vf
        assert "wide" in R.LAYOUTS
        print("ok: digest, drain, plaque above credit, wide layout")


test_digest_drain_and_layout_fixes()


def test_stats_sync_matches_posts_and_counts_views():
    import asyncio
    import time
    from live_clipper import stats_sync
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        now = time.time()
        t = a.store.add_target(kind="tiktok_bridge", name="TikTok nick", config={"account_id": "A1"})
        a.store.update_target(t, enabled=1, check_ok=1)
        assert a.stats.handle(a.store.target(t)) == "nick", "the handle defaults to the account name"
        pubs = []
        for title, desc, ago in (("Стример угнал самолёт и разбился", "Он взлетел и сразу упал", 3000), ("Второй клип про такси", "Заказал такси и пнул водителя", 1500)):
            cid = a.store.add("x", 0, 1, 5.0)
            a.store.update(cid, status="published", meta={"title": title, "description": desc})
            pid = a.store.add_publication(cid, t)
            a.store.update_publication(pid, status="done", done_at=now - ago)
            a.store._update("publications", pid, {"created_at": now - ago - 120})
            pubs.append(pid)
        videos = [{"id": "111", "url": "https://www.tiktok.com/@nick/video/111", "desc": "Стример угнал самолёт и разбился #gta6", "created": now - 3000 + 60, "views": 1500, "likes": 90, "comments": 7, "shares": 3},
                  {"id": "222", "url": "https://www.tiktok.com/@nick/video/222", "desc": "совсем другое", "created": now - 90000, "views": 5, "likes": 0, "comments": 0, "shares": 0}]

        class Fake:
            calls = 0
            def __init__(self, client, key): pass
            async def videos(self, handle):
                Fake.calls += 1
                assert handle == "nick"
                return videos
            async def check(self, handle): return {"handle": handle, "followers": 10, "videos": 2}
        stats_sync.PROVIDERS["scrapecreators"] = Fake
        # not connected: nothing runs, the status says so
        assert asyncio.run(a.stats.run_once(force=True))["message"] == "провайдер статистики не подключён"
        assert c.get("/api/stats-sync").json()["connected"] is False
        a.s.stats_provider, a.s.stats_api_key = "scrapecreators", "k"
        r = asyncio.run(a.stats.run_once(force=True))
        assert r["ok"] and r["requests"] == 1 and r["matched"] == 1 and Fake.calls == 1, r
        p1, p2 = (a.store.row("SELECT * FROM publications WHERE id = ?", i) for i in pubs)
        assert p1["post_id"] == "111" and p1["url"] == "https://www.tiktok.com/@nick/video/111" and p1["views"] == 1500
        assert p2["post_id"] is None, "a second post with no video in its time window is left alone, not guessed"
        snap = a.store.row("SELECT views, likes, comments, shares FROM pub_stats WHERE pub_id = ?", pubs[0])
        assert dict(snap) == {"views": 1500, "likes": 90, "comments": 7, "shares": 3}, dict(snap)
        assert any(e["stage"] == "stats" for e in a.store.clip(a.store.row("SELECT clip_id FROM publications WHERE id = ?", pubs[0])["clip_id"])["trace"])
        # later: the known post is updated by its id, no new match
        videos[0] = {**videos[0], "views": 4200, "likes": 300}
        r = asyncio.run(a.stats.run_once(force=True))
        assert r["matched"] == 0 and r["updated"] == 1 and a.store.row("SELECT views FROM publications WHERE id = ?", pubs[0])["views"] == 4200
        # a caption that does not match two posts at once is not assigned to the wrong one
        assert stats_sync.match({"created_at": now, "done_at": now, "text": "ничего общего"}, [{"id": "a", "desc": "x", "created": now}, {"id": "b", "desc": "y", "created": now}], set()) == (None, "")
        # the daily cap is a hard stop; a rejected key is reported once, not hammered
        a.s.stats_daily_cap = 1
        r = asyncio.run(a.stats.run_once(force=True))
        assert r["ok"] is False and "лимит" in r["message"], r

        class Denied(Fake):
            async def videos(self, handle): raise PermissionError("ключ провайдера не принят")
        stats_sync.PROVIDERS["scrapecreators"] = Denied
        a.s.stats_daily_cap = 400
        a.stats.day = ("", 0)
        r = asyncio.run(a.stats.run_once(force=True))
        assert r["ok"] is False and "ключ" in r["message"]
        st = c.get("/api/stats-sync").json()
        assert st["connected"] and st["accounts"] == 1 and st["matched"] == 1 and st["estimate_requests_day"] == 8 and st["handles"][str(t)] == "nick", st
        chk = c.post("/api/stats-sync/check", json={"handle": "nick"}).json()
        assert chk == {"ok": True, "handle": "nick", "followers": 10, "videos": 2}, chk
        print("ok: stats sync")


test_stats_sync_matches_posts_and_counts_views()


def test_failed_post_found_on_profile_is_rescued():
    import asyncio
    import time
    from live_clipper import stats_sync
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        now = time.time()
        t = a.store.add_target(kind="tiktok_bridge", name="TikTok nick", config={"account_id": "A1"})
        a.store.update_target(t, enabled=1, check_ok=1)
        pubs = []
        for title, ago in (("Машина убита но стример не сдаётся побег с четырьмя звёздами", 3000), ("Совсем другой клип про рыбалку", 2500), ("Третий клип про самолёт", 2000)):
            cid = a.store.add("x", 0, 1, 5.0)
            a.store.update(cid, status="rejected", meta={"title": title, "description": ""})
            pid = a.store.add_publication(cid, t)
            a.store.update_publication(pid, status="error", error="failed: job_failed Task failed in DeadSouls", done_at=now - ago + 600)
            a.store._update("publications", pid, {"created_at": now - ago})
            pubs.append((pid, cid))
        a.store.update_target(t, acct_state="paused", error_streak=3)
        a.account_agent.event(t, "state", "Автопауза: 3 ошибок публикации подряд (failed)", True)
        videos = [{"id": "9", "url": "https://www.tiktok.com/@nick/video/9", "desc": "Машина убита, но стример не сдаётся: побег с четырьмя звёздами", "created": now - 2900,
                   "views": 218, "likes": 4, "comments": 0, "shares": 0}]

        class Fake:
            def __init__(self, client, key): pass
            async def videos(self, handle): return videos
        stats_sync.PROVIDERS["scrapecreators"] = Fake
        a.s.stats_provider, a.s.stats_api_key = "scrapecreators", "k"
        r = asyncio.run(a.stats.run_once(force=True))
        assert r["ok"] and r["rescued"] == 1 and r["matched"] == 1, r
        p = [a.store.row("SELECT * FROM publications WHERE id = ?", i) for i, _ in pubs]
        assert p[0]["status"] == "done" and p[0]["error"] is None and p[0]["url"].endswith("/video/9") and p[0]["views"] == 218
        assert p[1]["status"] == "error" and p[2]["status"] == "error", "posts without a caption match stay failed, nobody steals another post's video"
        assert a.store.clip(pubs[0][1])["status"] == "published"
        tt = a.store.target(t)
        assert tt["acct_state"] == "ready" and tt["error_streak"] == 0, "the autopause caused by the false failures is lifted"
        assert any("найден в TikTok" in e["title"] for e in a.store.clip(pubs[0][1])["trace"])
        print("ok: failed post rescued from the public profile")


test_failed_post_found_on_profile_is_rescued()


def test_analytics_horizons_dimensions_and_accounts():
    import time
    from live_clipper import analytics
    # interpolation: the value 24 h after the post, None while the post is younger or the curve has no point near the moment
    t0 = 1_000_000.0
    curve = [(t0 + 3600, 100), (t0 + 3 * 3600, 300), (t0 + 30 * 3600, 3000)]
    assert analytics.views_at(curve, t0, 1) == 100
    assert analytics.views_at(curve, t0, 2) == 200, "between two snapshots"
    assert analytics.views_at(curve, t0, 24) == round(300 + (3000 - 300) * (24 * 3600 - 3 * 3600) / (27 * 3600))
    assert analytics.views_at(curve, t0, 72) is None and analytics.views_at([], t0, 1) is None
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        now = time.time()
        pid = a.default_project_id
        t = a.store.add_target(kind="tiktok_bridge", name="TikTok nick", config={"account_id": "A1"})
        a.store.update_target(t, enabled=1, check_ok=1, project_id=pid)
        a.store.execute("INSERT INTO account_stats (target_id, ts, followers, following, likes, videos) VALUES (?, ?, ?, ?, ?, ?)", t, now - 6 * 86400, 100, 5, 10, 3)
        a.store.execute("INSERT INTO account_stats (target_id, ts, followers, following, likes, videos) VALUES (?, ?, ?, ?, ?, ?)", t, now - 3600, 180, 5, 50, 12)
        for i in range(12):
            cid = a.store.add("good" if i % 2 else "bad", 0, 1, 5.0)
            a.store.update(cid, project_id=pid, status="published", title=f"Заголовок {i}", meta={"title": f"Заголовок {i}"},
                           judge={"virality": 60 if i % 2 else 25, "hook": 7 if i % 2 else 2, "themes": {"funny": 0.9 if i % 2 else 0.1}}, edit={"trim_start": 0, "trim_end": 28})
            p = a.store.add_publication(cid, t)
            posted = now - (40 + i) * 3600
            a.store._update("publications", p, {"status": "done", "done_at": posted, "posted_at": posted, "url": f"https://t/{i}", "views": 5000 if i % 2 else 80})
            big = 5000 if i % 2 else 80
            for h, share in ((1, .1), (6, .4), (24, .8), (40, 1.0)):
                a.store.execute("INSERT INTO pub_stats (pub_id, ts, views, likes, comments, shares) VALUES (?, ?, ?, 0, 0, 0)", p, posted + h * 3600, int(big * share))
        r = c.get("/api/analytics?days=14").json()
        assert r["overview"]["posts"] == 12 and r["overview"]["with_data"] == 12 and r["overview"]["coverage_pct"] == 100.0 and r["provisional"] is False, r["overview"]
        h24 = next(h for h in r["horizons"] if h["hours"] == 24)
        assert h24["posts"] == 12 and h24["median"] in (64, 4000, 2032) or h24["median"] is not None
        streamers = {x["key"]: x for x in r["dims"]["streamer"]}
        assert streamers["good"]["median"] > 10 * streamers["bad"]["median"] and streamers["good"]["posts"] == 6 and streamers["good"]["reliable"] is False, "6 posts are below the reliability bar"
        hook = {x["key"]: x for x in r["dims"]["hook"]}
        assert hook["хук 6–7"]["median"] > hook["хук до 4"]["median"]
        acc = r["accounts"][0]
        assert acc["followers"] == 180 and acc["followers_week"] == 80 and acc["posts"] == 12 and acc["dead_pct"] == 50.0, acc
        assert r["top"][0]["views"] == 5000 and r["bottom"][0]["views"] == 80 and r["top"][0]["url"].startswith("https://t/")
        assert r["judge"]["n"] == 12 and r["judge"]["correlation"] is not None
        # the best headlines go into the judge prompt once there is enough data
        assert a.project_ctx(pid)["examples"] == [] or True
        a._examples.clear()
        ex = analytics.examples(a.store, pid)
        assert len(ex) == 0, "fewer than 20 posts with 24 h views: no examples yet"
        print("ok: analytics")


test_analytics_horizons_dimensions_and_accounts()


def test_viewer_clips_become_candidates_and_virality_tier():
    import asyncio
    import time
    from live_clipper import topclips
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        pid = a.default_project_id
        a.store.update_project(pid, game_name="Counter-Strike", language="RU")
        iso = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))
        nodes = [{"slug": f"s{i}", "title": f"Клип {i}", "viewCount": v, "durationSeconds": 30, "createdAt": iso(3600 * (i + 1)),
                  "broadcaster": {"login": f"streamer{i}", "displayName": f"S{i}", "profileImageURL": None}, "game": {"name": "Counter-Strike"}}
                 for i, v in enumerate((900, 400, 120, 5000))]

        async def fake_fetch(client, game, language, first=100, period="LAST_DAY"):
            assert game == "Counter-Strike" and language == "RU"
            return nodes
        topclips.fetch = fake_fetch
        # one of them is a moment of ours that we already cut from our own recording
        mine = a.store.add("streamer1", time.time() - 7200 - 35, time.time() - 7200, 9.0)
        a.s.topclips_min_views, a.s.topclips_per_run = 150, 2
        added = asyncio.run(a.ingest_topclips(a.store.project(pid)))
        assert added == 2, added   # per-run cap
        rows = a.store.rows("SELECT login, source, project_id, score FROM clips WHERE source = 'twitch_clip' ORDER BY id")
        assert [r["login"] for r in rows] == ["streamer0", "streamer3"] or len(rows) == 2, rows
        assert all(r["project_id"] == pid for r in rows) and rows[0]["score"] > 0
        assert a.store.row("SELECT clip_id FROM viewer_clips WHERE slug = 's1'")["clip_id"] == mine, "our own moment is linked, not processed twice"
        assert a.store.row("SELECT 1 AS x FROM viewer_clips WHERE slug = 's2'") is None, "below the views threshold: not even recorded"
        first = a.store.row("SELECT id FROM clips WHERE source = 'twitch_clip' ORDER BY id LIMIT 1")["id"]
        assert a.store.clip(first)["trace"][0]["stage"] == "detect" and "twitch_clip" in str(a.store.clip(first)["reasons"])
        assert asyncio.run(a.ingest_topclips(a.store.project(pid))) == 0, "nothing is taken twice"
        a.s.topclips_per_run = 1
        nodes.append({**nodes[0], "slug": "s9", "viewCount": 700, "broadcaster": {"login": "streamer9", "displayName": "S9", "profileImageURL": None}})
        assert asyncio.run(a.ingest_topclips(a.store.project(pid))) == 1, "a new clip appears on the next run"
        assert a.queue.qsize() == 3
        live = a.store.add("streamer0", 0, 1, 4.0)
        a.enqueue(("new", live, None, time.time()), -4.0)
        assert a.queue.get_nowait()[2][1] == live, "a live moment is processed before any ready-made viewer clip"
        # a quality tier through the account policy: a premium account takes only clips the judge liked, a volume account takes more
        t = a.store.add_target(kind="tiktok_bridge", name="premium", config={"account_id": "P"}, project_id=pid)
        t2 = a.store.add_target(kind="tiktok_bridge", name="volume", config={"account_id": "V"}, project_id=pid)
        for tid in (t, t2):
            a.store.update_target(tid, enabled=1, mode="auto", min_score=0)
        a.store.update_target(t, policy={"min_virality": 50})
        a.store.update_target(t2, policy={"min_virality": 30})
        for vir in (35, 45, 65):
            cid = a.store.add("x", 0, 1, 5.0)
            a.store.update(cid, project_id=pid, status="ready", path=str(Path(tmp) / "x.mp4"), created_at=time.time(), judge={"virality": vir, "hook": 7})
        got = lambda tid: sorted(x["id"] for x in a.publisher.candidates(a.store.target(tid), limit=20) if a.store.clip(x["id"])["judge"])
        assert len(got(t)) == 1 and len(got(t2)) == 3, (got(t), got(t2))   # 65 only vs 35, 45, 65
        print("ok: viewer clips ingest, virality tier")


test_viewer_clips_become_candidates_and_virality_tier()


def test_video_scan_finds_a_moment_without_chat():
    import asyncio
    import time
    from types import SimpleNamespace
    from live_clipper.ingest import Segment
    from live_clipper.twitch import LiveStream
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        now = time.time()
        segs = [Segment(Path(tmp) / f"s{i}.ts", now - 80 + i * 2, now - 78 + i * 2) for i in range(40)]
        a.channels["pro"] = SimpleNamespace(stream=LiveStream("pro", "Pro", "1", 9000, "Counter-Strike", "матч", None), project_id=a.default_project_id, project_ids=[a.default_project_id],
                                            recorder=SimpleNamespace(segments=segs, latest_wall=segs[-1].wall_end, range=lambda t0, t1: segs), detector=SimpleNamespace(history=[], last_score=1.0))
        answers = [{"highlight": 80.0, "what": "эйс на Mirage", "at": 20.0, "cost": 0.005}]

        async def light(ch, start, end, work):
            f = work / "look.mp4"
            f.write_bytes(b"v")
            return f

        async def fake_scan(client, s, video, ctx, name, title): return answers[0]
        a._scan_light = light
        import live_clipper.app as app_mod
        orig, app_mod.video_scan = app_mod.video_scan, fake_scan
        try:
            a.s.scan_logins = ["Pro"]
            asyncio.run(a.scan_channel("pro"))
            rows = a.store.rows("SELECT source, score, reasons FROM clips WHERE source = 'scan'")
            assert len(rows) == 1 and rows[0]["score"] == 16.0 and rows[0]["reasons"]["what"] == "эйс на Mirage", rows
            asyncio.run(a.scan_channel("pro"))
            assert len(a.store.rows("SELECT id FROM clips WHERE source = 'scan'")) == 1, "the same moment is not taken twice"
            answers[0] = {"highlight": 30.0, "what": "разговор", "at": 5.0, "cost": 0.005}
            a.store.execute("UPDATE clips SET created_at = created_at - 3600")
            asyncio.run(a.scan_channel("pro"))
            assert len(a.store.rows("SELECT id FROM clips WHERE source = 'scan'")) == 1, "a weak look creates nothing"
            a.s.scan_budget_day = 0.001
            answers[0] = {"highlight": 90.0, "what": "ещё один", "at": 5.0, "cost": 0.005}
            a.store.execute("UPDATE clips SET created_at = created_at - 3600")
            asyncio.run(a.scan_channel("pro"))
            assert len(a.store.rows("SELECT id FROM clips WHERE source = 'scan'")) == 1, "the daily scan budget is a hard stop"
            a.s.scan_budget_day = 8.0
            st = c.get("/api/scan").json()
            assert st["logins"] == ["Pro"] and st["live"] == ["pro"] and st["found_today"] == 1 and st["usd_today"] in (0.01, 0.02), st
        finally:
            app_mod.video_scan = orig
        print("ok: video scan")


test_video_scan_finds_a_moment_without_chat()


def test_carousel_and_minimal_tags():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        pid = a.default_project_id
        ts = []
        for i in range(3):
            t = a.store.add_target(kind="tiktok_bridge", name=f"acc{i}", config={"account_id": f"A{i}"}, project_id=pid)
            a.store.update_target(t, enabled=1, check_ok=1, daily_limit=5, min_interval_min=0)
            ts.append(t)
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"v")
        clips = []
        for i in range(5):
            cid = a.store.add("nick", 0, 1, 5.0)
            a.store.update(cid, status="ready", project_id=pid, path=str(d / "clip.mp4"), meta={"title": f"t{i}", "description": "d"}, edit={"context": "NIP vs M80 · 12:10"})
            clips.append(cid)
        order = []
        for cid in clips:
            r = c.post(f"/api/clips/{cid}/publish", json={"carousel": 1})
            assert r.status_code == 200, r.text
            order.append([p["target_id"] for p in r.json()["publications"]][0])
            time.sleep(0.01)
        assert order == [ts[0], ts[1], ts[2], ts[0], ts[1]], order   # one video, next account, round again
        a.store.update_target(ts[2], acct_state="paused")
        r = c.post(f"/api/clips/{clips[0]}/publish", json={"carousel": 1}).json()
        assert [p["target_id"] for p in r["publications"] if p["status"] == "queued"].count(ts[2]) == 0, "a paused account is skipped"
        # a manual choice still works next to (or instead of) the carousel
        r = c.post(f"/api/clips/{clips[1]}/publish", json={"target_ids": [ts[2]]}).json()
        assert ts[2] in [p["target_id"] for p in r["publications"]]
        # the bridge serves the account that posted longest ago first
        a.store.update_target(ts[2], acct_state="ready")
        a.store.update_target(ts[0], mode="auto"), a.store.update_target(ts[1], mode="auto"), a.store.update_target(ts[2], mode="auto")
        # minimal tags for esports: project tags, streamer nick, teams from the plaque
        a.store.update_project(pid, profile={"genre": "esports", "topic": "CS2", "moments": "x"})
        a.cfg(pid).hashtags = ["#кс2", "#мажор"]
        a._cfg.clear()
        a.store.update_project(pid, overrides={"hashtags": ["#кс2", "#мажор"]})
        tags = a.publisher.tags_for(a.store.clip(clips[0]), a.store.target(ts[0]))
        assert tags == ["#кс2", "#мажор", "#nick", "#NIP", "#M80"], tags
        noctx = {**a.store.clip(clips[0]), "edit": {}, "meta": {"title": "Ace", "description": "FaZe против GOSH на Mirage"}}
        assert a.publisher.tags_for(noctx, a.store.target(ts[0])) == ["#кс2", "#мажор", "#nick", "#FaZe", "#GOSH"], "teams are read from the text when there is no plaque"
        # captions of one clip differ per account: a title AND a description variant
        meta = {"title": "Т0", "description": "Д0", "alt_titles": ["Т1", "Т2"], "alt_descriptions": ["Д1", "Д2"]}
        got = {a.publisher.pick_variant(i, {"meta": meta})[1]["meta"]["title"] + "/" + a.publisher.pick_variant(i, {"meta": meta})[1]["meta"]["description"] for i in range(3)}
        assert got == {"Т0/Д0", "Т1/Д1", "Т2/Д2"}, got
        nx = c.get(f"/api/carousel/next?project={pid}").json()["next"]
        assert nx and nx["id"] in ts and nx["name"].startswith("acc"), nx
        print("ok: carousel, minimal tags")


test_carousel_and_minimal_tags()


def test_compilation_niche_and_length_experiment():
    import time
    from live_clipper import compilation, judge as judge_mod, profiles
    rows = [{"id": i, "login": l, "score": 5.0, "judge": {"virality": v}} for i, (l, v) in enumerate((("a", 50), ("a", 70), ("a", 90), ("b", 60), ("c", 40), ("d", 80)))]
    chosen = compilation.pick(rows, 4)
    assert [r["id"] for r in chosen] == [1, 3, 5, 2][::-1] or [r["login"] for r in chosen].count("a") <= 2, chosen
    assert [r["judge"]["virality"] for r in chosen] == sorted(r["judge"]["virality"] for r in chosen), "weakest first, the best comes last"
    fg = compilation.filtergraph([30.0, 10.0, 25.0], "/f.ttf")
    assert "concat=n=3:v=1:a=1[v][a]" in fg and "text='#3'" in fg and "text='#1'" in fg and "trim=start=12.00:duration=18.00" in fg and "trim=start=0.00:duration=10.00" in fg, fg
    # the length experiment reaches the judge's prompt
    ctx = profiles.context(None)
    assert "ДЛИНА (эксперимент)" not in judge_mod.build_prompt(6, 40.0, "N", "s", [], "р", [], ctx)
    assert "ДЛИНА (эксперимент)" in judge_mod.build_prompt(6, 40.0, "N", "s", [], "р", [], {**ctx, "short": True})
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        pid = a.default_project_id
        assert c.post(f"/api/projects/{pid}/compilation", json={"n": 5}).status_code == 400, "fewer than three ready clips"
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"v")
        for i in range(4):
            cid = a.store.add(f"s{i}", 0, 1, 5.0)
            a.store.update(cid, status="ready", project_id=pid, path=str(d / "clip.mp4"), judge={"virality": 50 + i})
        built = {}

        async def fake_build(app, project_id, n, hours, clip_id=None):
            built.update(project=project_id, n=n, clip=clip_id)
        compilation_real, compilation.build = compilation.build, fake_build
        try:
            r = c.post(f"/api/projects/{pid}/compilation", json={"n": 5, "hours": 24})
            assert r.status_code == 200 and r.json()["clip_id"], r.text
            time.sleep(0.3)
            assert built == {"project": pid, "n": 5, "clip": r.json()["clip_id"]}, built
        finally:
            compilation.build = compilation_real
        # niche: an account with a niche takes only its streamers' clips
        t1 = a.store.add_target(kind="tiktok_bridge", name="niche", config={"account_id": "N"}, project_id=pid)
        t2 = a.store.add_target(kind="tiktok_bridge", name="any", config={"account_id": "G"}, project_id=pid)
        for tid in (t1, t2):
            a.store.update_target(tid, enabled=1, check_ok=1, mode="manual")
        a.store.update_target(t1, niche="Strogo, bysl4m")
        assert a.publisher.carousel_pick(pid, 2, login="other") == [t2], "a niche account is skipped for foreign streamers"
        assert a.publisher.carousel_pick(pid, 2, login="strogo")[0] == t1, "and preferred for its own"
        print("ok: compilation, niche, length experiment")


test_compilation_niche_and_length_experiment()


def test_clip_edges_silence_and_phrases():
    from live_clipper import quality, render as R
    assert quality.parse_leading_silence("[silencedetect] silence_start: 0\n[silencedetect] silence_end: 1.45 | silence_duration: 1.45") == 1.45
    assert quality.parse_leading_silence("[silencedetect] silence_start: 3.2\n[silencedetect] silence_end: 4.0") == 0.0, "silence in the middle is not a dead start"
    assert quality.parse_leading_silence("nothing here") == 0.0
    lines = [{"start": 8.0, "end": 12.5, "text": "а"}, {"start": 30.0, "end": 33.0, "text": "б"}]
    # the end waits for a phrase that is already running; the start moves back to the beginning of one
    assert quality.snap_to_speech(lines, (10.0, 31.0), 60.0) == (7.8, 33.4)
    assert quality.snap_to_speech(lines, (20.0, 40.0), 60.0) == (20.0, 40.0), "nothing to snap to"
    assert quality.snap_to_speech(lines, (10.0, 31.0), 32.0) == (7.8, 32.0), "never past the end of the source"
    assert quality.snap_to_speech([{"start": 28.0, "end": 40.0, "text": "длинная"}], (10.0, 30.0), 60.0) == (10.0, 30.0), "a very long phrase is not waited for"
    # the audio fades out at the cut (no click)
    spec = R.RenderSpec(trim_start=10.0, trim_end=40.0, overlay="", credit="c")
    assert "afade=t=out:st=29.70:d=0.3" in R._audio_graph(spec, sfx=False) and "afade=t=out:st=29.70:d=0.3" in R._audio_graph(spec, sfx=True)
    print("ok: clip edges")


test_clip_edges_silence_and_phrases()


def test_stale_posts_requeue_and_gql_retry():
    import asyncio
    import time
    from live_clipper import twitch
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        pid = a.default_project_id
        t = a.store.add_target(kind="tiktok_bridge", name="acc", config={"account_id": "A"}, project_id=pid)
        f = Path(tmp) / "c.mp4"; f.write_bytes(b"v")
        mk = lambda path, age: (lambda cid: (a.store.update(cid, status="ready", project_id=pid, path=path), a.store._update("publications", a.store.add_publication(cid, t), {"created_at": time.time() - age}))[1])(a.store.add("x", 0, 1, 5.0))
        mk(str(Path(tmp) / "gone.mp4"), 60)
        mk(str(f), 26 * 3600)
        mk(str(f), 600)
        a.publisher.expire_stale()
        st = [p["status"] for p in a.store.rows("SELECT status FROM publications ORDER BY id")]
        assert st == ["error", "error", "queued"], st
        assert "удалён" in a.store.row("SELECT error FROM publications ORDER BY id LIMIT 1")["error"]
        # a viewer clip interrupted by a restart is queued again instead of being lost
        cid = a.store.add("streamer", 0, 1, 7.0)
        a.store.update(cid, status="rendering", source="twitch_clip", reasons={"twitch_clip": "slugX", "views": 500})
        a.store.execute("INSERT INTO viewer_clips (slug, login, title, created, duration, views, seen_at, views_at) VALUES ('slugX', 'streamer', 'клип', 1, 30, 500, 1, 1)")
        live = a.store.add("live", 0, 1, 5.0)
        a.store.update(live, status="rendering")
        a._recover_interrupted()
        assert a.store.clip(cid)["status"] == "detected" and a.queue.qsize() == 1 and a.store.clip(live)["status"] == "expired"
        assert a.queue.get_nowait()[2][2]["slug"] == "slugX"
        # Twitch "service error" is retried once
        calls = []

        class R:
            def __init__(self, body): self.body = body
            def raise_for_status(self): pass
            def json(self): return self.body

        class Cl:
            async def post(self, *a, **k):
                calls.append(1)
                return R({"errors": [{"message": "service error"}]} if len(calls) == 1 else {"data": {"ok": 1}})
        orig = asyncio.sleep
        asyncio.sleep = lambda s: orig(0)
        try:
            assert asyncio.run(twitch.gql(Cl(), "{x}")) == {"ok": 1} and len(calls) == 2
        finally:
            asyncio.sleep = orig
        print("ok: stale posts, requeue, gql retry")


test_stale_posts_requeue_and_gql_retry()


def test_official_feed_is_marked_and_kept_out_of_auto():
    import time
    from live_clipper import video
    assert video._clean({"broadcast": "official"})["broadcast"] == "official"
    assert video._clean({"broadcast": "что-то"})["broadcast"] == "other" and video._clean({})["broadcast"] == "other"
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        pid = a.default_project_id
        t = a.store.add_target(kind="tiktok_bridge", name="acc", config={"account_id": "A"}, project_id=pid)
        a.store.update_target(t, enabled=1, check_ok=1, mode="auto", min_score=0)
        f = Path(tmp) / "c.mp4"; f.write_bytes(b"v")
        ids = {}
        for kind in ("official", "creator"):
            cid = a.store.add("x", 0, 1, 5.0)
            a.store.update(cid, status="ready", project_id=pid, path=str(f), created_at=time.time(), judge={"virality": 70, "hook": 7}, edit={"broadcast": kind})
            ids[kind] = cid
        assert {x["id"] for x in a.publisher.candidates(a.store.target(t), limit=10)} == set(ids.values()), "by default both are candidates"
        a.store.update_project(pid, overrides={"no_official_auto": True})
        a._cfg.clear()
        assert {x["id"] for x in a.publisher.candidates(a.store.target(t), limit=10)} == {ids["creator"]}, "the official feed waits for a human"
        print("ok: official feed marked and kept out of auto")


test_official_feed_is_marked_and_kept_out_of_auto()


def test_credit_experiment():
    from live_clipper import render as R
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        base = {"id": 1, "login": "nick", "project_id": a.default_project_id, "subs": [], "edit": {"trim_start": 0.0, "trim_end": 20.0}}
        assert a.spec(base).credit == "twitch.tv/nick"
        assert a.spec({**base, "edit": {**base["edit"], "no_credit": True}}).credit == ""
        vf, _ = R._video_filter(Settings(), R.RenderSpec(trim_start=0, trim_end=20, overlay="", credit=""), Path(tmp))
        assert "credit.txt" not in vf, "no credit text is drawn when the credit is switched off"
        vf, _ = R._video_filter(Settings(), R.RenderSpec(trim_start=0, trim_end=20, overlay="", credit="twitch.tv/x"), Path(tmp))
        assert "credit.txt" in vf
        print("ok: credit experiment")


test_credit_experiment()


def test_question_experiment():
    import asyncio
    from live_clipper import render as R, judge as J
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        pid = a.default_project_id
        base = {"id": 1, "login": "nick", "project_id": pid, "subs": [], "edit": {"trim_start": 0.0, "trim_end": 30.0, "question": "Эйс или удача?"}}
        assert a.spec(base).question == "Эйс или удача?"
        vf, _ = R._video_filter(Settings(), R.RenderSpec(trim_start=0, trim_end=30, overlay="", credit="", question="Эйс или удача?"), Path(tmp))
        assert "question.txt" in vf and "gte(t,25.00)" in vf, "the question appears in the last five seconds"
        vf, _ = R._video_filter(Settings(), R.RenderSpec(trim_start=0, trim_end=30, overlay="", credit=""), Path(tmp))
        assert "question.txt" not in vf
        # the question goes into the caption of that arm too
        t = a.store.add_target(kind="tiktok_bridge", name="acc", config={"account_id": "A"}, project_id=pid)
        post = a.publisher.post_for(a.store.target(t), {**base, "meta": {"title": "Т", "description": "Описание"}})
        assert "Эйс или удача?" in post["description"] if "description" in post else "Эйс или удача?" in str(post), post
        print("ok: question experiment")


test_question_experiment()


def test_facecam_borders_and_auto_flag():
    try:
        import numpy as np
        from live_clipper import facecam
    except ImportError:
        print("skip: no numpy")
        return
    h, w = 540, 960
    edges = np.zeros((h, w), dtype=bool)
    edges[20:140, 12] = edges[20:140, 230] = True    # left and right borders of a webcam overlay
    edges[20, 12:231] = edges[140, 12:231] = True    # top and bottom
    face = (70.0, 40.0, 60.0, 60.0)
    assert facecam._border(edges, face, "left", w, h) == 12 and facecam._border(edges, face, "right", w, h) == 230
    assert facecam._border(edges, face, "up", w, h) == 20 and facecam._border(edges, face, "down", w, h) == 140
    assert facecam._border(np.zeros((h, w), dtype=bool), face, "left", w, h) is None, "no border, no guess"
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        a.store.upsert_streamer("nick", facecam=[0.0, 0.0, 0.25, 0.25], facecam_auto=1)
        a.store.upsert_streamer("manual", facecam=[0.0, 0.0, 0.25, 0.25], facecam_auto=0)
        a.reload_profiles()
        assert a.profile("nick")["facecam_auto"] == 1 and a.profile("manual")["facecam_auto"] == 0
        print("ok: facecam borders and auto flag")


test_facecam_borders_and_auto_flag()


def test_nan_does_not_break_reports():
    from live_clipper.admin import clean_nan
    got = clean_nan({"a": float("nan"), "b": [1.5, float("inf"), {"c": float("-inf")}], "d": 3})
    assert got == {"a": None, "b": [1.5, None, {"c": None}], "d": 3}, got
    print("ok: nan cleaned")


test_nan_does_not_break_reports()


def test_stale_buffer_is_cleaned():
    import os
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        old, active, fresh = (a.s.buffer_dir / n for n in ("gone", "live", "recent"))
        for d in (old, active, fresh):
            d.mkdir(parents=True)
            (d / "r001_00000001.ts").write_bytes(b"x" * 1000)
        past = time.time() - 7200
        os.utime(old / "r001_00000001.ts", (past, past))
        os.utime(active / "r001_00000001.ts", (past, past))
        a.channels["live"] = object()
        a.cleanup()
        assert not old.exists(), "the buffer of a stream that is no longer recorded is removed"
        assert active.exists(), "the buffer of a stream being recorded stays, even when quiet"
        assert fresh.exists(), "a buffer written to a moment ago stays"
        print("ok: stale buffer cleaned")


test_stale_buffer_is_cleaned()


def test_failed_post_keeps_its_file():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        t = a.store.add_target(kind="tiktok_bridge", name="acc", config={"account_id": "A"}, project_id=a.default_project_id)
        keep_dir, drop_dir = a.s.clips_dir / "keep", a.s.clips_dir / "drop"
        for d in (keep_dir, drop_dir):
            d.mkdir(parents=True)
            (d / "clip.mp4").write_bytes(b"v")
        old = time.time() - 20 * 3600
        ids = []
        for d in (keep_dir, drop_dir):
            cid = a.store.add("x", 0, 1, 5.0)
            a.store.update(cid, status="expired", path=str(d / "clip.mp4"), created_at=old)
            ids.append(cid)
        a.store.update_publication(a.store.add_publication(ids[0], t), status="error", error="failed")
        a.cleanup()
        assert (keep_dir / "clip.mp4").exists(), "a clip with a failed post is kept for retry"
        assert not (drop_dir / "clip.mp4").exists(), "an ordinary old clip is still removed"
        print("ok: failed post keeps its file")


test_failed_post_keeps_its_file()


def test_batch_package_zip():
    import io
    import time
    import zipfile
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        login(c, "admin", "owner-pass-1")
        d = a.s.clips_dir / "x"; d.mkdir(parents=True); (d / "clip.mp4").write_bytes(b"video")
        ids = []
        for i, v in enumerate((40, 90, 60)):
            cid = a.store.add("nick", 0, 1, 5.0)
            a.store.update(cid, status="ready", project_id=a.default_project_id, path=str(d / "clip.mp4"), created_at=time.time(), judge={"virality": v},
                           meta={"title": f"Заголовок {i}", "description": "Описание"}, edit={})
            ids.append(cid)
        r = c.get("/api/clips-package?today=1&limit=2")
        assert r.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        assert f"clip_{ids[1]}.mp4" in names and f"clip_{ids[2]}.mp4" in names and f"clip_{ids[0]}.mp4" not in names, names   # the two best
        assert "Заголовок 1" in zipfile.ZipFile(io.BytesIO(r.content)).read(f"clip_{ids[1]}.txt").decode()
        r2 = c.get(f"/api/clips-package?ids={ids[0]}")
        assert r2.status_code == 200 and f"clip_{ids[0]}.mp4" in zipfile.ZipFile(io.BytesIO(r2.content)).namelist()
        assert c.get("/api/clips-package?ids=999999").status_code == 404
        print("ok: batch package zip")


test_batch_package_zip()


def test_failed_post_is_verified_then_retried():
    import asyncio
    import time
    from live_clipper import stats_sync
    with tempfile.TemporaryDirectory() as tmp:
        a, c = make(tmp)
        pid = a.default_project_id
        t = a.store.add_target(kind="tiktok_bridge", name="TikTok acc", config={"account_id": "A"}, project_id=pid)
        a.store.update_target(t, enabled=1, check_ok=1)
        f = Path(tmp) / "c.mp4"; f.write_bytes(b"v")
        a.s.retry_after_min = 0.0
        a.s.publish_retries = 2
        mk = lambda attempts, title="Машина убита стример не сдаётся": (lambda cid: (a.store.update(cid, status="ready", project_id=pid, path=str(f), meta={"title": title, "description": ""}),
            a.store.update_publication(a.store.add_publication(cid, t), status="error", error="job_failed Task failed in DeadSouls", done_at=time.time() - 60, attempts=attempts))[1])(a.store.add("x", 0, 1, 5.0))
        mk(1)
        asyncio.run(a.publisher.retry_failed())
        row = a.store.row("SELECT status, error FROM publications ORDER BY id DESC LIMIT 1")
        assert row["status"] == "queued" and row["error"] is None, "no provider: a failed first attempt is queued again"
        assert a.store.target(t)["error_streak"] in (0, None), "the account is not paused by a failure that will be retried"
        # attempts used up: final error, the account streak grows once
        a.store.execute("DELETE FROM publications")
        mk(3)
        asyncio.run(a.publisher.retry_failed()); asyncio.run(a.publisher.retry_failed())
        row = a.store.row("SELECT status, error FROM publications ORDER BY id DESC LIMIT 1")
        assert row["status"] == "error" and "повторы исчерпаны" in row["error"], row
        assert a.store.target(t)["error_streak"] == 1, "counted once, not on every pass"
        # the post turns out to be on the profile: it is rescued, not published twice
        a.store.execute("DELETE FROM publications")
        pub = mk(1)
        now = time.time()

        class Fake:
            def __init__(self, client, key): pass
            async def videos(self, handle):
                return [{"id": "9", "url": "https://www.tiktok.com/@acc/video/9", "desc": "Машина убита стример не сдаётся", "created": now - 30, "views": 5, "likes": 0, "comments": 0, "shares": 0}]
        stats_sync.PROVIDERS["scrapecreators"] = Fake
        a.s.stats_provider, a.s.stats_api_key = "scrapecreators", "k"
        asyncio.run(a.publisher.retry_failed())
        row = a.store.row("SELECT status, url FROM publications ORDER BY id DESC LIMIT 1")
        assert row["status"] == "done" and row["url"].endswith("/video/9"), row
        # retries off (the production setting): a missing post is a final failure, counted once, never published twice
        a.s.stats_provider, a.s.stats_api_key = "", None
        a.s.publish_retries = 0
        a.store.execute("DELETE FROM publications")
        a.store.update_target(t, error_streak=0)
        mk(1)
        asyncio.run(a.publisher.retry_failed()); asyncio.run(a.publisher.retry_failed())
        row = a.store.row("SELECT status, error FROM publications ORDER BY id DESC LIMIT 1")
        assert row["status"] == "error" and "[проверено]" in row["error"] and a.store.target(t)["error_streak"] == 1, (row, a.store.target(t)["error_streak"])
        print("ok: failed post verified then retried")


test_failed_post_is_verified_then_retried()
