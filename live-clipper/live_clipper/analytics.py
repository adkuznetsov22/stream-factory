"""Performance analytics inside the panel: what the posts actually got and what that says about content, accounts and the scoring.

Source of numbers: the views curve (pub_stats) fed by the external provider or by hand. Everything is computed from the database, nothing is invented:
a group with few posts is shown but marked as not yet reliable, and posts too young for the chosen horizon are counted separately."""
import statistics
import time

MSK = 3 * 3600
HIT = 1000          # a post "took off" with this many views
MIN_N = 8           # smaller groups are shown, but flagged as unreliable
HORIZONS = (1, 6, 24, 72)
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


def views_at(curve: list[tuple[float, int]], t0: float, hours: float) -> int | None:
    """Views `hours` after the post went out, interpolated between snapshots; None while the post is younger or the curve has no point near."""
    target = t0 + hours * 3600
    if not curve or curve[-1][0] < target - 0.1 * hours * 3600 - 600:
        return None
    prev = None
    for ts, v in curve:
        if ts >= target:
            if prev is None:
                return v if ts - target <= 1800 else None
            (t1, v1), (t2, v2) = prev, (ts, v)
            return round(v1 + (v2 - v1) * (target - t1) / max(t2 - t1, 1))
        prev = (ts, v)
    return curve[-1][1] if target - curve[-1][0] <= 0.1 * hours * 3600 + 600 else None


def _pct(xs: list[float], q: float):
    xs = sorted(xs)
    return xs[min(int(len(xs) * q), len(xs) - 1)] if xs else None


def _stat(xs: list[int]) -> dict:
    return {"posts": len(xs), "avg": round(sum(xs) / len(xs)) if xs else None, "median": round(statistics.median(xs)) if xs else None,
            "p90": round(_pct(xs, 0.9)) if xs else None, "hit_pct": round(100 * sum(1 for v in xs if v >= HIT) / len(xs), 1) if xs else None}


def _bucket(v, edges: list[tuple[float, str]], default: str = "нет данных") -> str:
    if v is None:
        return default
    for hi, label in edges:
        if v < hi:
            return label
    return edges[-1][1]


def load(store, days: int, project: int = 0, until: float | None = None) -> list[dict]:
    now = until or time.time()
    rows = store.rows(
        "SELECT p.id, p.target_id, p.views, p.url, p.variant, p.post_id, COALESCE(p.posted_at, p.done_at) AS t0, t.name AS account, "
        "c.id AS clip_id, c.login, c.project_id, c.judge, c.meta, c.edit, c.title, c.src_duration FROM publications p "
        "JOIN clips c ON c.id = p.clip_id JOIN targets t ON t.id = p.target_id "
        "WHERE p.status = 'done' AND COALESCE(p.posted_at, p.done_at) BETWEEN ? AND ?" + (" AND c.project_id = ?" if project else ""),
        now - days * 86400, now, *([project] if project else []))
    curves: dict = {}
    if rows:
        ids = [r["id"] for r in rows]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for s in store.rows(f"SELECT pub_id, ts, views FROM pub_stats WHERE pub_id IN ({','.join('?' * len(chunk))}) ORDER BY ts", *chunk):
                curves.setdefault(s["pub_id"], []).append((s["ts"], s["views"]))
    cfg = {t["id"]: (t.get("config") or {}) for t in store.targets()}   # the config column is encrypted: read it through the store
    out = []
    for r in rows:
        curve = curves.get(r["id"], [])
        t0 = r["t0"] or 0
        latest = curve[-1][1] if curve else r["views"]
        judge = r["judge"] if isinstance(r["judge"], dict) else {}
        themes = judge.get("themes") if isinstance(judge.get("themes"), dict) else {}
        top_theme = max(themes.items(), key=lambda kv: kv[1] or 0) if themes else None
        edit = r["edit"] if isinstance(r["edit"], dict) else {}
        dur = (edit.get("trim_end", 0) - edit.get("trim_start", 0)) or r["src_duration"]
        tcfg = cfg.get(r["target_id"], {})
        out.append({**r, "curve": curve, "latest": latest, "age_h": (now - t0) / 3600, "h": {h: views_at(curve, t0, h) for h in HORIZONS},
                    "virality": judge.get("virality"), "hook": judge.get("hook"), "dur": dur, "hook_type": judge.get("hook_type") or "не определён",
                    "ab": {"short": "короткая (12–20 с)", "long": "обычная"}.get(edit.get("ab"), "не в эксперименте"), "credit_arm": edit.get("credit_arm") or "не в эксперименте", "question_arm": edit.get("question_arm") or "не в эксперименте",
                    "theme": top_theme[0] if top_theme and (top_theme[1] or 0) >= 0.5 else "без выраженной темы",
                    "handle": str(tcfg.get("handle") or r["account"]).replace("TikTok ", "")})
    return out


def dimension(posts: list[dict], key, metric, title: str, baseline: float | None) -> list[dict]:
    groups: dict = {}
    for p in posts:
        m = metric(p)
        if m is not None:
            groups.setdefault(key(p), []).append(m)
    rows = []
    for k, xs in groups.items():
        st = _stat(xs)
        rows.append({"key": k, **st, "vs_median": round(st["median"] / baseline, 2) if baseline else None, "reliable": len(xs) >= MIN_N})
    rows.sort(key=lambda r: (not r["reliable"], -(r["median"] or 0)))
    return rows


def build(store, days: int = 14, project: int = 0, goal: int = HIT) -> dict:
    now = time.time()
    posts = load(store, days, project)
    done_all = len(posts)
    with_data = [p for p in posts if p["latest"] is not None]
    mature = [p for p in with_data if p["age_h"] >= 24]
    use24 = len(mature) >= MIN_N
    metric_name = "просмотры через 24 часа" if use24 else "просмотры сейчас (предварительно: постов старше суток мало)"
    metric = (lambda p: p["h"][24]) if use24 else (lambda p: p["latest"] if p["age_h"] >= 6 else None)
    base_vals = [metric(p) for p in posts if metric(p) is not None]
    baseline = statistics.median(base_vals) if base_vals else None
    latest = [p["latest"] for p in with_data]

    horizons = []
    for h in HORIZONS:
        xs = [p["h"][h] for p in posts if p["h"][h] is not None]
        horizons.append({"hours": h, **_stat(xs)})

    by_day: dict = {}
    for p in with_data:
        d = time.strftime("%Y-%m-%d", time.gmtime((p["t0"] or 0) + MSK))
        e = by_day.setdefault(d, {"day": d, "posts": 0, "views": 0})
        e["posts"] += 1
        e["views"] += p["latest"] or 0

    dims = {
        "streamer": dimension(posts, lambda p: p["login"], metric, "стример", baseline),
        "theme": dimension(posts, lambda p: p["theme"], metric, "тема", baseline),
        "account": dimension(posts, lambda p: p["handle"], metric, "аккаунт", baseline),
        "variant": dimension(posts, lambda p: "основной заголовок" if not p["variant"] else f"вариант {p['variant']}", metric, "заголовок", baseline),
        "hour": dimension(posts, lambda p: _bucket(time.gmtime((p["t0"] or 0) + MSK).tm_hour, [(6, "00–06"), (12, "06–12"), (18, "12–18"), (24, "18–24")]) + " МСК", metric, "время", baseline),
        "weekday": dimension(posts, lambda p: WEEKDAYS[time.gmtime((p["t0"] or 0) + MSK).tm_wday], metric, "день недели", baseline),
        "hook": dimension(posts, lambda p: _bucket(p["hook"], [(4, "хук до 4"), (6, "хук 4–5"), (8, "хук 6–7"), (11, "хук 8+")]), metric, "хук", baseline),
        "virality": dimension(posts, lambda p: _bucket(p["virality"], [(30, "до 30"), (40, "30–40"), (50, "40–50"), (60, "50–60"), (101, "от 60")]), metric, "оценка судьи", baseline),
        "hook_type": dimension(posts, lambda p: p["hook_type"], metric, "тип хука", baseline),
        "ab": dimension([p for p in posts if p["ab"] != "не в эксперименте"], lambda p: p["ab"], metric, "эксперимент длины", baseline),
        "credit": dimension([p for p in posts if p["credit_arm"] != "не в эксперименте"], lambda p: p["credit_arm"], metric, "подпись в видео", baseline),
        "question": dimension([p for p in posts if p["question_arm"] != "не в эксперименте"], lambda p: p["question_arm"], metric, "вопрос зрителям", baseline),
        "duration": dimension(posts, lambda p: _bucket(p["dur"], [(20, "до 20 с"), (30, "20–30 с"), (40, "30–40 с"), (999, "от 40 с")]), metric, "длительность", baseline),
    }
    if not project:
        names = {r["id"]: r["name"] for r in store.projects()}
        dims["project"] = dimension(posts, lambda p: names.get(p["project_id"], "?"), metric, "проект", baseline)

    # accounts: growth of the account itself and how its posts do
    accounts = []
    targets = {t["id"]: t for t in store.targets(project_id=project) if t["kind"] == "tiktok_bridge"}
    for tid, t in targets.items():
        mine = [p for p in posts if p["target_id"] == tid]
        snaps = store.rows("SELECT ts, followers, likes, videos FROM account_stats WHERE target_id = ? ORDER BY ts", tid)
        week = [s for s in snaps if s["ts"] >= now - 7 * 86400]
        vals = [metric(p) for p in mine if metric(p) is not None]
        accounts.append({"id": tid, "name": t["name"], "handle": str((t.get("config") or {}).get("handle") or t["name"]).replace("TikTok ", ""), "state": t.get("acct_state") or "new",
                         "followers": snaps[-1]["followers"] if snaps else None, "followers_week": (snaps[-1]["followers"] - week[0]["followers"]) if len(week) >= 2 else None,
                         "likes": snaps[-1]["likes"] if snaps else None, "posts": len(mine), **{k: v for k, v in _stat(vals).items() if k != "posts"},
                         "dead_pct": round(100 * sum(1 for v in vals if v < 100) / len(vals), 1) if vals else None,
                         "last_post": max((p["t0"] for p in mine), default=None)})
    accounts.sort(key=lambda a: (a["median"] is None, -(a["median"] or 0)))

    def post_view(p):
        return {"id": p["id"], "clip_id": p["clip_id"], "title": p["title"], "login": p["login"], "account": p["handle"], "url": p["url"], "views": p["latest"], "v24": p["h"][24],
                "virality": p["virality"], "hook": p["hook"], "age_h": round(p["age_h"], 1)}
    ranked = sorted((p for p in with_data if p["age_h"] >= 6), key=lambda p: -(p["latest"] or 0))

    # does the judge's score predict the views? (rank correlation)
    pairs = [(p["virality"], metric(p)) for p in posts if p["virality"] is not None and metric(p) is not None]
    corr = None
    if len(pairs) >= 3:
        def ranks(xs):
            order = sorted(range(len(xs)), key=lambda i: xs[i])
            r = [0.0] * len(xs)
            for rank, i in enumerate(order):
                r[i] = rank
            return r
        a, b = ranks([x for x, _ in pairs]), ranks([y for _, y in pairs])
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        den = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
        corr = round(sum((x - ma) * (y - mb) for x, y in zip(a, b)) / den, 2) if den else None

    insights = []
    if len(base_vals) < MIN_N:
        insights.append(f"Постов с цифрами пока {len(base_vals)}: для выводов нужно не меньше {MIN_N}. Таблицы ниже ориентировочные.")
    for name, label in (("streamer", "стример"), ("theme", "тема"), ("hour", "время публикации"), ("duration", "длительность"), ("hook", "хук")):
        rel = [r for r in dims[name] if r["reliable"]]
        if len(rel) >= 2 and rel[0]["median"] and rel[-1]["median"] is not None and rel[0]["median"] >= 1.5 * max(rel[-1]["median"], 1):
            insights.append(f"{label.capitalize()}: «{rel[0]['key']}» даёт медиану {rel[0]['median']} просмотров против {rel[-1]['median']} у «{rel[-1]['key']}».")
    if corr is not None and len(pairs) >= 20:
        insights.append("Оценка судьи " + ("хорошо предсказывает просмотры" if corr >= 0.3 else "слабо связана с просмотрами: пересмотрите критерии" if corr >= 0.1 else "не предсказывает просмотры") + f" (корреляция {corr}, постов {len(pairs)}).")
    return {"days": days, "metric": metric_name, "provisional": not use24, "baseline_median": round(baseline) if baseline is not None else None,
            "overview": {"posts": done_all, "with_data": len(with_data), "coverage_pct": round(100 * len(with_data) / done_all, 1) if done_all else None, "views_total": sum(latest),
                         **{k: v for k, v in _stat(latest).items() if k != "posts"}, "mature": len(mature), "hit_threshold": HIT},
            "horizons": horizons, "by_day": sorted(by_day.values(), key=lambda e: e["day"]), "dims": dims, "accounts": accounts,
            "top": [post_view(p) for p in ranked[:8]], "bottom": [post_view(p) for p in ranked[::-1][:5]],
            "judge": {"correlation": corr, "n": len(pairs)}, "insights": insights, "source": {}}


def examples(store, project: int, n: int = 5) -> list[str]:
    """Headlines that did best in this project (relative to their account): a hint for the next headlines, only with enough data."""
    posts = [p for p in load(store, 30, project) if p["h"][24] is not None and p["title"]]
    if len(posts) < 20:
        return []
    by_acc: dict = {}
    for p in posts:
        by_acc.setdefault(p["target_id"], []).append(p["h"][24])
    med = {k: max(statistics.median(v), 1) for k, v in by_acc.items()}
    ranked = sorted(posts, key=lambda p: -(p["h"][24] / med[p["target_id"]]))
    out, seen = [], set()
    for p in ranked:
        t = (p["meta"].get("title") if isinstance(p["meta"], dict) else None) or p["title"]
        if t and t not in seen and p["h"][24] >= 2 * med[p["target_id"]]:
            seen.add(t)
            out.append(t)
        if len(out) >= n:
            break
    return out
