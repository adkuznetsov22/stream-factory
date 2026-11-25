"""Local bridge: takes ready clips from Live Clipper and hands them to DeadSouls' local TikTok API (upload jobs only).

Runs on the computer where DeadSouls is open (its API listens on 127.0.0.1 only). Python 3.10+, standard library.
One clip goes to one account exactly once; limits, intervals and quiet hours are set per account in the Live Clipper panel.

  export CLIPPER_URL=https://your-panel
  export CLIPPER_BRIDGE_TOKEN=<token from the panel: Площадки -> Мост TikTok>
  export DEADSOULS_TIKTOK_API_KEY=<publish key from the DeadSouls API tab>
  export BRIDGE_ID=pc-1        # optional name of this computer (default: its hostname); needed when DeadSouls runs on several computers
  python3 deadsouls_bridge.py
"""
import http.client
import json
import os
import secrets
import socket
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PANEL = os.environ.get("CLIPPER_URL", "").rstrip("/")
PANEL_TOKEN = os.environ.get("CLIPPER_BRIDGE_TOKEN", "")
DS_KEY = os.environ.get("DEADSOULS_TIKTOK_API_KEY", "")
BRIDGE_ID = (os.environ.get("BRIDGE_ID") or socket.gethostname() or "main")[:60]
POLL_SEC, JOB_TIMEOUT_SEC = 5, 1800


def panel(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(PANEL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {PANEL_TOKEN}", "Content-Type": "application/json", "X-Bridge-Id": BRIDGE_ID})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def deadsouls(method: str, path: str, *, body: bytes | None = None, content_type: str | None = None, idem: str | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", 3311, timeout=300)
    headers = {"Authorization": f"Bearer {DS_KEY}", "Accept": "application/json"}
    if content_type:
        headers["Content-Type"] = content_type
    if idem:
        headers["Idempotency-Key"] = idem
    try:
        conn.request(method, "/v1" + path, body=body, headers=headers)
        r = conn.getresponse()
        data = json.loads(r.read() or b"{}")
        if r.status >= 400:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            raise RuntimeError(f"DeadSouls HTTP {r.status}: {err.get('code', 'error')}: {err.get('message', data)}")
        return data
    finally:
        conn.close()


def upload_video(path: Path) -> str:
    """Stream the multipart body: even a 512 MiB video never sits in memory."""
    boundary = "lc-" + secrets.token_hex(16)
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"upload.mp4\"\r\n"
            "Content-Type: video/mp4\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    conn = http.client.HTTPConnection("127.0.0.1", 3311, timeout=300)
    try:
        conn.putrequest("POST", "/v1/videos")
        conn.putheader("Authorization", f"Bearer {DS_KEY}")
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(len(head) + path.stat().st_size + len(tail)))
        conn.endheaders()
        conn.send(head)
        with path.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                conn.send(chunk)
        conn.send(tail)
        r = conn.getresponse()
        data = json.loads(r.read() or b"{}")
        if r.status >= 400:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            raise RuntimeError(f"DeadSouls HTTP {r.status}: {err.get('code', 'error')}: {err.get('message', data)}")
        return data["videoId"]
    finally:
        conn.close()


WAIT = os.environ.get("BRIDGE_WAIT") == "1"   # 1 = old behaviour: block until DeadSouls finishes each task
TRACK: dict = {}   # task id -> job, so that the final state is printed once; the panel finalises the publication itself
PARALLEL = int(os.environ.get("BRIDGE_PARALLEL", "1"))   # tasks that run at the same time; phones handle one task at once, a burst makes DeadSouls fail them
RETRYABLE = ("HTTP 503", "HTTP 403", "Connection refused", "timed out")


def run_job(job: dict) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        video = Path(tmp) / "clip.mp4"
        req = urllib.request.Request(f"{PANEL}/api/bridge/video/{job['clip_id']}?lang={job.get('lang', 'ru')}", headers={"Authorization": f"Bearer {PANEL_TOKEN}"})
        with urllib.request.urlopen(req, timeout=300) as r:
            video.write_bytes(r.read())
        video_id = upload_video(video)
    spec = {"type": "upload", "videoId": video_id, "accountIds": [job["account_id"]], "caption": job["caption"][:2200]}
    if job.get("device_pool"):
        spec["devicePool"] = job["device_pool"]
    if job.get("hashtags"):
        spec["hashtags"] = job["hashtags"]
    if job.get("run_at"):
        spec["runAt"] = job["run_at"]
    created = deadsouls("POST", "/jobs", idem=f"lc-{job['pub_id']}-{job.get('attempt', 1)}", content_type="application/json", body=json.dumps(spec).encode())
    panel("POST", f"/api/bridge/{job['pub_id']}/progress", {"job_id": created["id"]})
    if not WAIT:
        TRACK[created["id"]] = job
        return {"pending": True, "job_id": created["id"]}
    deadline = time.time() + JOB_TIMEOUT_SEC + (30 * 86400 if job.get("run_at") else 0)
    while time.time() < deadline:
        state = deadsouls("GET", f"/jobs/{created['id']}")
        if state["status"] == "done":
            return {"ok": True, "url": None, "job_id": created["id"]}
        if state["status"] in ("failed", "cancelled"):
            print("   ответ DeadSouls по задаче:", json.dumps(state, ensure_ascii=False)[:1500])
            return {"ok": False, "job_id": created["id"],
                    "error": f"{state['status']}: {state.get('errorCode') or ''} {state.get('error') or ''}".strip()}
        time.sleep(10)
    return {"ok": False, "job_id": created["id"], "error": "DeadSouls не завершил задачу вовремя"}


def settle(jobs: list[dict]) -> int:
    """Print the final state of finished tasks once; returns how many immediate (not scheduled for later) tasks are still running."""
    for j in jobs:
        if j.get("id") in TRACK and j.get("status") in ("done", "failed", "cancelled"):
            job = TRACK.pop(j["id"])
            print(f"   итог задачи {j['id']} (клип #{job['clip_id']} → {job['target']}): {j.get('status')}"
                  + ("" if j.get("status") == "done" else " " + json.dumps(j, ensure_ascii=False)[:1500]))
    return sum(1 for job in TRACK.values() if not job.get("run_at"))


def running_now() -> int:
    try:
        return settle((deadsouls("GET", "/jobs") or {}).get("jobs", []))
    except Exception:
        return sum(1 for job in TRACK.values() if not job.get("run_at"))


def heartbeat(cancel_done: list[int]) -> list[dict]:
    """Tell the panel the bridge is alive (accounts and DeadSouls health) and fetch pending cancel requests."""
    try:
        accounts = deadsouls("GET", "/accounts")
        accounts = accounts.get("accounts", accounts) if isinstance(accounts, dict) else accounts
        health = deadsouls("GET", "/health")
        jobs = (deadsouls("GET", "/jobs") or {}).get("jobs", [])
    except Exception as e:
        accounts, health, jobs = [], {"error": str(e)[:200]}, []
    settle(jobs)
    slim = [{"id": j.get("id"), "status": j.get("status"), "errorCode": j.get("errorCode"), "error": j.get("error")} for j in jobs]
    return panel("POST", "/api/bridge/state", {"bridge_id": BRIDGE_ID, "accounts": accounts, "health": health, "jobs": slim, "cancel_done": cancel_done}).get("cancel", [])


def main() -> int:
    if not (PANEL and PANEL_TOKEN and DS_KEY):
        print("Задайте CLIPPER_URL, CLIPPER_BRIDGE_TOKEN и DEADSOULS_TIKTOK_API_KEY")
        return 2
    print(f"Мост «{BRIDGE_ID}» запущен. Ctrl+C — остановить.")
    cancelled: list[int] = []
    last_beat = 0.0
    while True:
        try:
            if time.time() - last_beat > 30:
                last_beat = time.time()
                for item in heartbeat(cancelled):
                    try:
                        deadsouls("POST", f"/jobs/{item['job_id']}/cancel")
                    except Exception as e:
                        print("отмена не удалась:", e)
                    cancelled.append(item["pub_id"])
                cancelled = cancelled[-50:]
            if not WAIT and PARALLEL > 0 and TRACK and running_now() >= PARALLEL:
                time.sleep(POLL_SEC)   # the previous task is still on the phone: do not start another one on top of it
                continue
            job = panel("GET", "/api/bridge/next")["job"]
            if not job:
                time.sleep(POLL_SEC)
                continue
            print(f"клип #{job['clip_id']} → {job['target']} (аккаунт {job['account_id']})" + (f", на {job['run_at']}" if job.get("run_at") else ""))
            try:
                result = run_job(job)
            except Exception as e:
                text = str(e)
                result = {"ok": False, "error": text, "retry": any(x in text for x in RETRYABLE)}
            if not result.get("pending"):
                panel("POST", f"/api/bridge/{job['pub_id']}/result", result)
            if result.get("pending"):
                print("   поставлено в DeadSouls, итог придёт сам (задача", result["job_id"] + ")")
                continue
            print("  ", "ок" if result["ok"] else ("повтор позже: " if result.get("retry") else "ошибка: ") + result["error"])
        except KeyboardInterrupt:
            return 0
        except Exception as e:
            print("сбой связи с панелью:", e)
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    sys.exit(main())
