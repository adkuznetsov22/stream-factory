"""Account manager: reads how every account performs and keeps it healthy.

Rule-based on purpose: each decision is explainable and logged. Three levels per account:
  observe - only shows the health state;
  suggest - adds advice with an "apply" button (default);
  act     - applies protective actions itself (pause, lower the daily limit); raising limits always stays manual.
It never runs warm-up or any other activity on the account: it only decides how much and whether the service posts.
"""
import json
import logging
import statistics
import time

log = logging.getLogger(__name__)

DEAD_VIEWS = 100          # a mature post below this is "dead"
MIN_POSTS = 5             # fewer mature posts: not enough data to judge
MATURE_SEC = 86400        # views of younger posts are still growing
COOLDOWN_SEC = 72 * 3600   # after any state/limit change the agent leaves the account alone to see the effect
MAX_LIMIT = 6             # the agent never suggests more than this per day
AUTONOMY = ("observe", "suggest", "act")
LABELS = {
    "no_data": ("мало данных", "muted"), "ok": ("норма", "ok"), "strong": ("сильный", "ok"),
    "declining": ("падение охватов", "warn"), "restricted": ("похоже на ограничение", "err"), "errors": ("ошибки публикации", "err"),
}


def metrics(store, t: dict, now: float | None = None) -> dict:
    now = now or time.time()
    rows = store.rows("SELECT p.views, p.done_at FROM publications p WHERE p.target_id = ? AND p.status = 'done' AND p.done_at > ? "
                      "AND p.views IS NOT NULL ORDER BY p.done_at", t["id"], now - 14 * 86400)
    mature = [r for r in rows if r["done_at"] < now - MATURE_SEC]
    last7 = [r for r in mature if r["done_at"] > now - 7 * 86400]
    avg = lambda xs: round(sum(x["views"] for x in xs) / len(xs)) if xs else None
    recent, before = mature[-3:], mature[-8:-3]
    trend = round(avg(recent) / avg(before), 2) if len(recent) == 3 and len(before) >= 2 and avg(before) else None
    last = store.row("SELECT done_at FROM publications WHERE target_id = ? AND status = 'done' ORDER BY done_at DESC LIMIT 1", t["id"])
    return {"posts_mature": len(mature), "posts_7d": len(last7), "avg_7d": avg(last7), "trend": trend,
            "zero_share": round(sum(1 for r in last7 if r["views"] < DEAD_VIEWS) / len(last7), 2) if last7 else None,
            "days_since_post": round((now - last["done_at"]) / 86400, 1) if last else None}


def peer_median(store, t: dict, default_project: int, now: float | None = None) -> float | None:
    """Median views of mature posts across the account's project: what 'normal' means here."""
    now = now or time.time()
    pid = t.get("project_id") or default_project
    views = [r["views"] for r in store.rows(
        "SELECT p.views FROM publications p JOIN clips c ON c.id = p.clip_id WHERE p.status = 'done' AND p.views IS NOT NULL "
        "AND p.done_at BETWEEN ? AND ? AND COALESCE(c.project_id, ?) = ?", now - 14 * 86400, now - MATURE_SEC, default_project, pid)]
    return statistics.median(views) if len(views) >= 10 else None


def assess(m: dict, t: dict, peer: float | None) -> dict:
    """Health label plus the advice that follows from it."""
    streak, limit = t.get("error_streak") or 0, t.get("daily_limit") or 1
    advice: list[dict] = []
    label = "no_data"
    if streak >= 2:
        label = "errors"
    elif m["posts_mature"] >= MIN_POSTS and m["avg_7d"] is not None:
        avg = m["avg_7d"]
        dead = (m["zero_share"] or 0) >= 0.6 and (avg < DEAD_VIEWS or (peer and avg < 0.25 * peer))
        if dead:
            label = "restricted"
            advice.append({"action": "pause", "protective": True, "text": (
                f"Охваты упали почти до нуля: в {round(m['zero_share'] * 100)}% последних постов меньше {DEAD_VIEWS} просмотров"
                + (f", типичный пост проекта набирает {round(peer)}" if peer else "")
                + ". Похоже на ограничение аккаунта. Поставить на паузу и проверить его вручную.")})
        elif m["trend"] is not None and m["trend"] < 0.4:
            label = "declining"
            if limit > 1:
                advice.append({"action": "limit", "value": limit - 1, "protective": True,
                               "text": f"Охваты последних постов упали до {round(m['trend'] * 100)}% от прежних. Снизить частоту с {limit} до {limit - 1} в сутки."})
        elif peer and avg > 1.3 * peer and (m["zero_share"] or 0) == 0:
            label = "strong"
            if limit < MAX_LIMIT:
                advice.append({"action": "limit", "value": limit + 1, "protective": False,
                               "text": f"Аккаунт стабильно выше нормы проекта ({avg} против {round(peer)}). Можно поднять частоту с {limit} до {limit + 1} в сутки."})
        else:
            label = "ok"
    return {"label": label, "text": LABELS[label][0], "tone": LABELS[label][1], "advice": advice}


class AccountAgent:
    def __init__(self, app):
        self.app, self.store = app, app.store

    def event(self, target_id: int, kind: str, text: str, auto: bool = False, action: dict | None = None) -> int:
        cur = self.store.execute("INSERT INTO acct_events (ts, target_id, kind, text, auto, action) VALUES (?, ?, ?, ?, ?, ?)",
                                 time.time(), target_id, kind, text, int(auto), json.dumps(action) if action else None)
        return cur.lastrowid

    def open_advice(self, target_id: int) -> list[dict]:
        rows = self.store.rows("SELECT id, ts, text, action FROM acct_events WHERE target_id = ? AND kind = 'advice' AND applied = 0 "
                               "AND dismissed = 0 ORDER BY id DESC", target_id)
        return [{**r, "action": json.loads(r["action"]) if r["action"] else {}} for r in rows]

    def view(self, t: dict, now: float | None = None) -> dict:
        m = metrics(self.store, t, now)
        a = assess(m, t, peer_median(self.store, t, self.app.default_project_id, now))
        return {**m, "label": a["label"], "text": a["text"], "tone": a["tone"], "autonomy": t.get("autonomy") or "suggest"}

    def apply(self, target_id: int, action: dict, auto: bool, note: str = ""):
        t = self.store.target(target_id)
        if action["action"] == "pause":
            self.store.update_target(target_id, acct_state="paused")
            self.event(target_id, "state", "Аккаунт поставлен на паузу" + (f": {note}" if note else ""), auto)
        elif action["action"] == "limit":
            self.store.update_target(target_id, daily_limit=int(action["value"]))
            self.event(target_id, "limit", f"Лимит в сутки: {t['daily_limit']} → {int(action['value'])}" + (f". {note}" if note else ""), auto)

    def run_once(self, now: float | None = None) -> int:
        """Evaluate every enabled account; returns the number of actions applied or advice added."""
        done = 0
        for t in self.store.targets():
            mode = t.get("autonomy") or "suggest"
            if mode == "observe" or not t.get("enabled") or t.get("acct_state") in ("paused", "banned", "limited"):
                continue
            if self.store.row("SELECT 1 AS x FROM acct_events WHERE target_id = ? AND kind IN ('state', 'limit') AND ts > ?",
                              t["id"], (now or time.time()) - COOLDOWN_SEC):
                continue
            m = metrics(self.store, t, now)
            a = assess(m, t, peer_median(self.store, t, self.app.default_project_id, now))
            for adv in a["advice"]:
                if mode == "act" and adv["protective"]:
                    self.apply(t["id"], adv, True, adv["text"])
                    self.app.monitor.alert(f"agent:{t['id']}", f"Аккаунт «{t['name']}»: {adv['text']}")
                    done += 1
                elif not any(x["action"].get("action") == adv["action"] and x["action"].get("value") == adv.get("value")
                             for x in self.open_advice(t["id"])):
                    self.event(t["id"], "advice", adv["text"], False, {k: adv[k] for k in ("action", "value") if k in adv})
                    if adv["protective"]:
                        self.app.monitor.alert(f"agent:{t['id']}", f"Аккаунт «{t['name']}»: {adv['text']}")
                    done += 1
        return done
