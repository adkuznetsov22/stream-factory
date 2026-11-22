"""Check the Live Clipper <-> DeadSouls chain without publishing anything.

  export CLIPPER_URL=https://your-panel
  export CLIPPER_BRIDGE_TOKEN=<panel: Площадки -> Токен моста>
  export DEADSOULS_TIKTOK_API_KEY=<DeadSouls API tab, publish key>
  python3 check_setup.py
"""
import http.client
import json
import os
import urllib.error
import urllib.request

PANEL = os.environ.get("CLIPPER_URL", "").rstrip("/")
PANEL_TOKEN = os.environ.get("CLIPPER_BRIDGE_TOKEN", "")
DS_KEY = os.environ.get("DEADSOULS_TIKTOK_API_KEY", "")
FAILED = []


def step(name, fn):
    try:
        detail = fn()
        print(f"  OK   {name}" + (f" — {detail}" if detail else ""))
        return True
    except Exception as e:
        print(f"  FAIL {name}: {e}")
        FAILED.append(name)
        return False


def panel_get(path):
    req = urllib.request.Request(PANEL + path, headers={"Authorization": f"Bearer {PANEL_TOKEN}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def ds_get(path):
    conn = http.client.HTTPConnection("127.0.0.1", 3311, timeout=20)
    try:
        conn.request("GET", "/v1" + path, headers={"Authorization": f"Bearer {DS_KEY}", "Accept": "application/json"})
        r = conn.getresponse()
        data = json.loads(r.read() or b"{}")
        if r.status >= 400:
            err = data.get("error", {}) if isinstance(data, dict) else {}
            raise RuntimeError(f"HTTP {r.status}: {err.get('code', 'error')}: {err.get('message', data)}")
        return data
    finally:
        conn.close()


print("Проверка настроек")
step("переменные окружения", lambda: (_ for _ in ()).throw(RuntimeError("задайте CLIPPER_URL, CLIPPER_BRIDGE_TOKEN, DEADSOULS_TIKTOK_API_KEY"))
     if not (PANEL and PANEL_TOKEN and DS_KEY) else "все три заданы")

print("\n1. Панель Live Clipper")
step("панель отвечает и токен моста верный", lambda: "очередь пуста, это нормально" if panel_get("/api/bridge/next")["job"] is None else "есть клип в очереди")

print("\n2. DeadSouls")
def health():
    h = ds_get("/health")
    return f"модуль {h.get('version')}, планировщик {'подключён' if h.get('schedulerConnected') else 'НЕ подключён (откройте интерфейс DeadSouls)'}"
step("API включён, ключ и лицензия в порядке", health)
def accounts():
    data = ds_get("/accounts")
    accs = data.get("accounts", data) if isinstance(data, dict) else data
    if not accs:
        raise RuntimeError("аккаунтов нет: добавьте их в интерфейсе DeadSouls")
    for a in accs:
        print(f"       аккаунт: id={a.get('id')} имя={a.get('name')} статус={a.get('status')} группа={a.get('accountGroup')}")
    return f"аккаунтов: {len(accs)}"
step("аккаунты читаются", accounts)
step("список задач читается", lambda: f"задач в календаре: {len((ds_get('/jobs') or {}).get('jobs', []))}")

print("\nИтог:", "ВСЁ РАБОТАЕТ, можно делать тестовую публикацию." if not FAILED else f"не пройдено: {', '.join(FAILED)}. Пришлите этот вывод (без ключей) разработчику.")
