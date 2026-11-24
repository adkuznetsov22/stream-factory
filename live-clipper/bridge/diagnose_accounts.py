"""Why are the DeadSouls accounts 'offline' and why do publish tasks fail? Read-only: nothing is published or changed.

Run on the computer where DeadSouls is open:   python diagnose_accounts.py
The key is read from DEADSOULS_TIKTOK_API_KEY or from run_bridge.bat next to this file and is never printed.
Send the whole output (it is also saved to diagnose_output.txt next to the script) to the developer.
"""
import http.client
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEY = os.environ.get("DEADSOULS_TIKTOK_API_KEY", "")
if not KEY and (HERE / "run_bridge.bat").exists():
    m = re.search(r'DEADSOULS_TIKTOK_API_KEY=([^"\r\n]+)', (HERE / "run_bridge.bat").read_text(errors="ignore"))
    KEY = m.group(1).strip() if m else ""
SECRET = re.compile(r"pass|token|key|secret|cookie|session|auth|credential|proxy", re.I)
FAILED_JOBS = ("agent_api_17ab5a220d58b878b335f8be", "agent_api_8c07e8639cde11c67b2ac513", "agent_api_875326fbc10d832ddcd46d7a")
LOG = []


def out(*a):
    line = " ".join(str(x) for x in a)
    print(line)
    LOG.append(line)


def mask(x):
    if isinstance(x, dict):
        return {k: ("***" if SECRET.search(k) and v else mask(v)) for k, v in x.items()}
    if isinstance(x, list):
        return [mask(v) for v in x]
    return x


def get(path):
    conn = http.client.HTTPConnection("127.0.0.1", 3311, timeout=20)
    try:
        conn.request("GET", "/v1" + path, headers={"Authorization": f"Bearer {KEY}", "Accept": "application/json"})
        r = conn.getresponse()
        raw = r.read()
        try:
            return r.status, json.loads(raw or b"{}")
        except ValueError:
            return r.status, raw[:300].decode(errors="ignore")
    except Exception as e:
        return 0, str(e)
    finally:
        conn.close()


def show(title, path, limit=1500):
    status, data = get(path)
    out(f"\n--- {title}  GET /v1{path}  -> HTTP {status}")
    text = json.dumps(mask(data), ensure_ascii=False, indent=1) if not isinstance(data, str) else data
    out(text[:limit] + (" ...(обрезано)" if len(text) > limit else ""))
    return status, data


if not KEY:
    sys.exit("Нет ключа: задайте DEADSOULS_TIKTOK_API_KEY или положите скрипт рядом с заполненным run_bridge.bat")

out("Диагностика DeadSouls (только чтение)")
show("здоровье", "/health")
st, data = get("/accounts")
accs = (data.get("accounts", data) if isinstance(data, dict) else data) if st == 200 else []
out(f"\n--- аккаунты: {len(accs)} | HTTP {st}")
out("статусы:", {s: sum(1 for a in accs if a.get("status") == s) for s in {a.get("status") for a in accs}})
out("все поля первого аккаунта:", json.dumps(mask(accs[0]), ensure_ascii=False) if accs else "-")
extra = sorted({k for a in accs for k in a} - {"id", "name", "status", "accountGroup"})
out("дополнительные поля в аккаунтах (устройство, прокси и т.д.):", extra or "нет: API отдаёт только id, имя, статус, группу")
if accs:
    show("карточка одного аккаунта", f"/accounts/{accs[0]['id']}")

for title, path in (("устройства", "/devices"), ("пулы устройств", "/device-pools"), ("пулы (вариант)", "/pools"), ("видео", "/videos")):
    show(title, path, 900)

st, data = get("/jobs")
jobs = (data.get("jobs", data) if isinstance(data, dict) else data) if st == 200 else []
out(f"\n--- задачи в календаре: {len(jobs)} | HTTP {st}")
for j in (jobs or [])[-10:]:
    out("  ", json.dumps(mask({k: j.get(k) for k in ("id", "status", "type", "errorCode", "error", "runAt", "accountIds")}), ensure_ascii=False))
for jid in FAILED_JOBS:
    show(f"упавшая задача {jid}", f"/jobs/{jid}", 2500)

(HERE / "diagnose_output.txt").write_text("\n".join(LOG), encoding="utf-8")
out("\nГотово. Вывод сохранён в diagnose_output.txt (ключи скрыты). Пришлите его.")
