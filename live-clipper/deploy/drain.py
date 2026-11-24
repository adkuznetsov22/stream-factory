"""Before a restart: wait until no clip is being built (up to 4 minutes), so that a deploy does not throw moments away.

  LC_SMOKE_URL=https://panel LC_SMOKE_USER=admin LC_SMOKE_PASSWORD=... python3 deploy/drain.py
"""
import json
import os
import sys
import time
import urllib.request
from http.cookiejar import CookieJar

BASE = os.environ.get("LC_SMOKE_URL", "").rstrip("/")
USER, PASSWORD = os.environ.get("LC_SMOKE_USER", "admin"), os.environ.get("LC_SMOKE_PASSWORD", "")
if not (BASE and PASSWORD):
    sys.exit(0)
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def call(path, data=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data is not None else None, headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=30) as r:
        return json.load(r)


try:
    call("/api/login", {"login": USER, "password": PASSWORD})
    deadline = time.time() + 240
    while time.time() < deadline:
        busy = call("/api/drain")["busy"]
        if busy == 0:
            print("  в работе клипов нет, перезапускаем")
            break
        print(f"  в работе клипов: {busy}, ждём")
        time.sleep(10)
except Exception as e:
    print("  не удалось проверить очередь, перезапускаем как есть:", e)
