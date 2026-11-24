"""Post-deploy smoke check: login, every API the panel pages call, and that every JS/CSS file of the build is served.

  LC_SMOKE_URL=https://panel LC_SMOKE_USER=admin LC_SMOKE_PASSWORD=... python3 deploy/smoke.py
"""
import json
import os
import re
import sys
import urllib.request
from http.cookiejar import CookieJar

BASE = os.environ.get("LC_SMOKE_URL", "").rstrip("/")
USER, PASSWORD = os.environ.get("LC_SMOKE_USER", "admin"), os.environ.get("LC_SMOKE_PASSWORD", "")
if not (BASE and PASSWORD):
    print("smoke: пропущен (задайте LC_SMOKE_URL и LC_SMOKE_PASSWORD)")
    sys.exit(0)

opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
failed = []


def get(path, data=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=60) as r:
        return r.status, r.read()


def check(name, fn):
    try:
        fn()
        print(f"  ok    {name}")
    except Exception as e:
        failed.append(name)
        print(f"  FAIL  {name}: {e}")


check("вход", lambda: get("/api/login", {"login": USER, "password": PASSWORD}))
html = get("/")[1].decode()
assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
check(f"файлы сборки из index.html ({len(assets)})", lambda: [get(a) for a in assets] and None)
for path in ("/api/me", "/api/status", "/api/health", "/api/clips?view=review&limit=20", "/api/clips?view=errors&limit=5", "/api/targets",
             "/api/accounts", "/api/bridge-info", "/api/streamers", "/api/projects", "/api/stats?days=7", "/api/scoring-audit?days=7", "/api/drain", "/api/carousel/next?project=0", "/api/scan", "/api/analytics?days=14", "/api/stats-sync", "/api/digest", "/api/stats/insights", "/api/projects/report?days=7", "/api/stats/calibration", "/api/stats/experiments", "/api/publications/views-template.csv", "/api/project-presets",
             "/api/publications?target_id=0&status_=", "/api/settings", "/api/brain", "/api/users"):
    check(path, lambda p=path: get(p))


def chunk_files():
    main = next(a for a in assets if a.endswith(".js"))
    names = set(re.findall(r'"\./([A-Za-z]+-[A-Za-z0-9_-]+\.js)"', get(main)[1].decode()))
    for n in names:
        get("/assets/" + n)


check("страницы (ленивые куски) отдаются", chunk_files)
print("smoke:", "ВСЁ В ПОРЯДКЕ" if not failed else f"ПРОВАЛЕНО: {', '.join(failed)}")
sys.exit(1 if failed else 0)
