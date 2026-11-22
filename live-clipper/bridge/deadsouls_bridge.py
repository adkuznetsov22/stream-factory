"""Local bridge: takes ready clips from Live Clipper and hands them to DeadSouls' local TikTok API (upload jobs only).

Runs on the computer where DeadSouls is open (its API listens on 127.0.0.1 only). Python 3.10+, standard library.
One clip goes to one account exactly once; limits, intervals and quiet hours are set per account in the Live Clipper panel.

  export CLIPPER_URL=https://your-panel
  export CLIPPER_BRIDGE_TOKEN=<token from the panel: Площадки -> Мост TikTok>
  export DEADSOULS_TIKTOK_API_KEY=<publish key from the DeadSouls API tab>
  python3 deadsouls_bridge.py
"""
import http.client
import json
import os
import secrets
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PANEL = os.environ.get("CLIPPER_URL", "").rstrip("/")
PANEL_TOKEN = os.environ.get("CLIPPER_BRIDGE_TOKEN", "")
DS_KEY = os.environ.get("DEADSOULS_TIKTOK_API_KEY", "")
POLL_SEC, JOB_TIMEOUT_SEC = 20, 1800


def panel(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(PANEL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {PANEL_TOKEN}", "Content-Type": "application/json"})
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
    boundary = "lc-" + secrets.token_hex(16)
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"upload.mp4\"\r\n"
            "Content-Type: video/mp4\r\n\r\n").encode()
    body = head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    return deadsouls("POST", "/videos", body=body, content_type=f"multipart/form-data; boundary={boundary}")["videoId"]


def run_job(job: dict) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        video = Path(tmp) / "clip.mp4"
        req = urllib.request.Request(f"{PANEL}/api/bridge/video/{job['clip_id']}", headers={"Authorization": f"Bearer {PANEL_TOKEN}"})
        with urllib.request.urlopen(req, timeout=300) as r:
            video.write_bytes(r.read())
        video_id = upload_video(video)
    created = deadsouls("POST", "/jobs", idem=f"lc-{job['pub_id']}", content_type="application/json", body=json.dumps(
        {"type": "upload", "videoId": video_id, "accountIds": [job["account_id"]], "caption": job["caption"][:2200]}).encode())
    deadline = time.time() + JOB_TIMEOUT_SEC
    while time.time() < deadline:
        state = deadsouls("GET", f"/jobs/{created['id']}")
        if state["status"] == "done":
            return {"ok": True, "url": None}
        if state["status"] in ("failed", "cancelled"):
            return {"ok": False, "error": f"{state['status']}: {state.get('message') or state.get('errorCode') or ''}"}
        time.sleep(10)
    return {"ok": False, "error": "DeadSouls не завершил задачу вовремя"}


def main() -> int:
    if not (PANEL and PANEL_TOKEN and DS_KEY):
        print("Задайте CLIPPER_URL, CLIPPER_BRIDGE_TOKEN и DEADSOULS_TIKTOK_API_KEY")
        return 2
    print("Мост запущен. Ctrl+C — остановить.")
    while True:
        try:
            job = panel("GET", "/api/bridge/next")["job"]
            if not job:
                time.sleep(POLL_SEC)
                continue
            print(f"клип #{job['clip_id']} → {job['target']} (аккаунт {job['account_id']})")
            try:
                result = run_job(job)
            except Exception as e:
                result = {"ok": False, "error": str(e)}
            panel("POST", f"/api/bridge/{job['pub_id']}/result", result)
            print("  ", "опубликовано" if result["ok"] else f"ошибка: {result['error']}")
        except KeyboardInterrupt:
            return 0
        except Exception as e:
            print("сбой связи с панелью:", e)
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    sys.exit(main())
