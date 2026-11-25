import base64
import json
import sqlite3
import threading
import time
from pathlib import Path

from cryptography.fernet import Fernet

SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY, login TEXT, moment_start REAL, moment_end REAL, score REAL,
    title TEXT, path TEXT, status TEXT, published TEXT, timings TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, login TEXT UNIQUE, name TEXT, role TEXT DEFAULT 'moderator', pw_hash TEXT,
    active INTEGER DEFAULT 1, created_at REAL, last_login_at REAL);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, ts REAL, user_id INTEGER, user_login TEXT, action TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS audit_ts ON audit (ts);
CREATE TABLE IF NOT EXISTS acct_events (
    id INTEGER PRIMARY KEY, ts REAL, target_id INTEGER, kind TEXT, text TEXT, auto INTEGER DEFAULT 0, action TEXT,
    applied INTEGER DEFAULT 0, dismissed INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS acct_events_target ON acct_events (target_id, ts);
CREATE TABLE IF NOT EXISTS pub_stats (pub_id INTEGER, ts REAL, views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER);
CREATE INDEX IF NOT EXISTS pub_stats_pub ON pub_stats (pub_id, ts);
CREATE TABLE IF NOT EXISTS account_stats (target_id INTEGER, ts REAL, followers INTEGER, following INTEGER, likes INTEGER, videos INTEGER);
CREATE INDEX IF NOT EXISTS account_stats_t ON account_stats (target_id, ts);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY, name TEXT, game_name TEXT, language TEXT DEFAULT 'RU', min_viewers INTEGER DEFAULT 5000,
    max_streams INTEGER DEFAULT 8, auto_discover INTEGER DEFAULT 1, created_at REAL);
CREATE TABLE IF NOT EXISTS targets (
    id INTEGER PRIMARY KEY, kind TEXT, name TEXT, config TEXT, enabled INTEGER DEFAULT 0,
    mode TEXT DEFAULT 'auto', daily_limit INTEGER DEFAULT 50, min_score REAL DEFAULT 8,
    min_interval_min REAL DEFAULT 5, created_at REAL);
CREATE TABLE IF NOT EXISTS publications (
    id INTEGER PRIMARY KEY, clip_id INTEGER, target_id INTEGER, status TEXT, url TEXT, error TEXT,
    created_at REAL, done_at REAL, UNIQUE (clip_id, target_id));
CREATE INDEX IF NOT EXISTS pub_target ON publications (target_id, status, done_at);
CREATE TABLE IF NOT EXISTS streamers (
    login TEXT PRIMARY KEY, display_name TEXT, avatar TEXT, list TEXT DEFAULT 'white', layout TEXT DEFAULT '',
    facecam TEXT, sensitivity REAL DEFAULT 1.0, hashtags TEXT, created_at REAL, last_live_at REAL);
CREATE TABLE IF NOT EXISTS streamer_projects (
    login TEXT, project_id INTEGER, list TEXT DEFAULT 'white', PRIMARY KEY (login, project_id));
CREATE TABLE IF NOT EXISTS viewer_clips (
    slug TEXT PRIMARY KEY, login TEXT, title TEXT, created REAL, duration REAL, views INTEGER,
    curator TEXT, seen_at REAL, views_at REAL, clip_id INTEGER);
CREATE INDEX IF NOT EXISTS vc_login ON viewer_clips (login, created);
CREATE TABLE IF NOT EXISTS features (
    login TEXT, sec INTEGER, chat REAL, users INTEGER, z_chat REAL, z_audio REAL, loud REAL,
    laugh INTEGER, shock INTEGER, hype INTEGER, clipword INTEGER, viewers INTEGER, PRIMARY KEY (login, sec));
"""
COLUMNS = {
    "clips": {"meta": "TEXT", "transcript": "TEXT", "manual": "INTEGER DEFAULT 0", "error": "TEXT", "reasons": "TEXT",
              "subs": "TEXT", "edit": "TEXT", "src_path": "TEXT", "src_duration": "REAL", "duplicate_of": "INTEGER",
              "version": "INTEGER DEFAULT 1", "updated_at": "REAL", "stream_title": "TEXT",
              "source": "TEXT", "judge": "TEXT", "safety": "TEXT", "rank": "REAL", "label": "REAL", "project_id": "INTEGER",
              "trace": "TEXT", "human": "TEXT", "human_note": "TEXT", "review_path": "TEXT"},
    "targets": {"niche": "TEXT", "quiet_from": "INTEGER", "quiet_to": "INTEGER", "caption": "TEXT", "checked_at": "REAL",
                "check_message": "TEXT", "check_ok": "INTEGER", "policy": "TEXT", "project_id": "INTEGER",
                "acct_state": "TEXT DEFAULT 'new'", "note": "TEXT", "error_streak": "INTEGER DEFAULT 0",
                "autonomy": "TEXT DEFAULT 'suggest'", "rubric": "TEXT", "exp_group": "TEXT", "lang": "TEXT DEFAULT 'ru'"},
    "streamers": {"project_id": "INTEGER", "facecam_auto": "INTEGER"},
    "projects": {"profile": "TEXT", "overrides": "TEXT", "goal_views_day": "INTEGER", "ai_budget_day": "REAL", "fixed_cost_month": "REAL", "client_name": "TEXT", "report_token": "TEXT"},
    "publications": {"posted_at": "REAL", "post_id": "TEXT", "remote": "TEXT", "views": "INTEGER", "views_at": "REAL", "deleted": "INTEGER DEFAULT 0", "scheduled_at": "REAL", "attempts": "INTEGER DEFAULT 0", "variant": "INTEGER DEFAULT 0"},
}
INDEXES = [
    "CREATE INDEX IF NOT EXISTS clips_status_created ON clips (status, created_at)",
    "CREATE INDEX IF NOT EXISTS clips_project ON clips (project_id, status, created_at)",
    "CREATE INDEX IF NOT EXISTS clips_login ON clips (login, created_at)",
    "CREATE INDEX IF NOT EXISTS pub_clip ON publications (clip_id)",
]
JSON_FIELDS = {"judge", "safety", "policy", "published", "timings", "meta", "config", "reasons", "subs", "edit", "remote", "facecam", "hashtags", "profile", "overrides", "rubric", "trace"}


def _decode(row: dict) -> dict:
    for k in JSON_FIELDS & row.keys():
        if isinstance(row[k], str):
            try:
                row[k] = json.loads(row[k])
            except ValueError:
                pass
    return row


# AI spend of a clip: judge plus title generation, in USD as reported by the provider
COST_SQL = "(COALESCE(CAST(json_extract(judge, '$.cost') AS REAL), 0) + COALESCE(CAST(json_extract(meta, '$.cost') AS REAL), 0) + COALESCE(CAST(json_extract(meta, '$.cost_en') AS REAL), 0) + COALESCE(CAST(json_extract(meta, '$.cost_sub') AS REAL), 0) + COALESCE(CAST(json_extract(meta, '$.cost_critic') AS REAL), 0) + COALESCE(CAST(json_extract(meta, '$.cost_video') AS REAL), 0))"
SECRET_SETTINGS = {"openai_api_key", "openrouter_api_key", "stats_api_key"}


class Store:
    def __init__(self, path: Path, secret: bytes | None = None):
        self.path = path
        self.fernet = Fernet(base64.urlsafe_b64encode(secret)) if secret else None
        path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.db.executescript(SCHEMA)
        for table, cols in COLUMNS.items():
            have = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        for ddl in INDEXES:
            self.db.execute(ddl)
        self.db.commit()
        self.migrate_encryption()

    @property
    def db(self) -> sqlite3.Connection:
        """One connection per thread (WAL allows parallel readers), so slow API queries never block the event loop."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=15)
            conn.row_factory = sqlite3.Row
            for pragma in ("journal_mode=WAL", "synchronous=NORMAL", "busy_timeout=15000", "cache_size=-32000",
                           "temp_store=MEMORY"):
                conn.execute(f"PRAGMA {pragma}")
            self._local.conn = conn
        return conn

    # ---- encryption of stored keys (targets.config, secret settings) ----
    def _enc(self, text: str) -> str:
        return "enc:" + self.fernet.encrypt(text.encode()).decode() if self.fernet else text

    def _dec(self, text):
        if isinstance(text, str) and text.startswith("enc:") and self.fernet:
            return self.fernet.decrypt(text[4:].encode()).decode()
        return text

    def migrate_encryption(self):
        if not self.fernet:
            return
        for r in self.db.execute("SELECT id, config FROM targets WHERE config IS NOT NULL AND config NOT LIKE 'enc:%'").fetchall():
            self.db.execute("UPDATE targets SET config = ? WHERE id = ?", (self._enc(r["config"]), r["id"]))
        for r in self.db.execute("SELECT key, value FROM settings").fetchall():
            if r["key"] in SECRET_SETTINGS and not r["value"].startswith("enc:"):
                self.db.execute("UPDATE settings SET value = ? WHERE key = ?", (self._enc(r["value"]), r["key"]))
        self.db.commit()

    def backup(self, keep: int = 14) -> Path:
        """Consistent online copy of the database into <data>/backups, oldest copies are pruned."""
        folder = self.path.parent / "backups"
        folder.mkdir(exist_ok=True)
        dest = folder / time.strftime("clips-%Y%m%d-%H%M%S.db")
        dst = sqlite3.connect(dest)
        try:
            self.db.backup(dst)
        finally:
            dst.close()
        for old in sorted(folder.glob("clips-*.db"))[:-max(keep, 1)]:
            old.unlink(missing_ok=True)
        return dest

    def rows(self, sql: str, *args) -> list[dict]:
        out = []
        for r in self.db.execute(sql, args):
            d = dict(r)
            if "config" in d:
                d["config"] = self._dec(d["config"])
            out.append(_decode(d))
        return out

    def row(self, sql: str, *args) -> dict | None:
        r = self.rows(sql, *args)
        return r[0] if r else None

    def _update(self, table: str, row_id, fields: dict, key: str = "id"):
        if not fields:
            return
        fields = {k: json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS and v is not None else v
                  for k, v in fields.items()}
        if table == "targets" and isinstance(fields.get("config"), str):
            fields["config"] = self._enc(fields["config"])
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE {table} SET {cols} WHERE {key} = ?", (*fields.values(), row_id))
        self.db.commit()

    def execute(self, sql: str, *args):
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur

    # clips
    def add(self, login: str, start: float, end: float, score: float, manual: bool = False) -> int:
        cur = self.db.execute(
            "INSERT INTO clips (login, moment_start, moment_end, score, status, manual, created_at) VALUES (?,?,?,?,?,?,?)",
            (login, start, end, score, "detected", int(manual), time.time()),
        )
        self.db.commit()
        return cur.lastrowid

    def update(self, clip_id: int, **fields):
        self._update("clips", clip_id, fields)

    def clip(self, clip_id: int) -> dict | None:
        return self.row("SELECT * FROM clips WHERE id = ?", clip_id)

    def add_trace(self, clip_id: int, stage: str, title: str, verdict: str | None = None, **detail):
        """One step of the clip's decision timeline (what was looked at, what was concluded). Appended atomically."""
        item = {"t": round(time.time(), 2), "stage": stage, "title": title, "verdict": verdict, "detail": detail or None}
        self.execute("UPDATE clips SET trace = json_insert(COALESCE(trace, '[]'), '$[#]', json(?)) WHERE id = ?",
                     json.dumps(item, ensure_ascii=False, default=str), clip_id)

    def recent(self, limit: int = 20) -> list[dict]:
        return self.rows("SELECT * FROM clips ORDER BY id DESC LIMIT ?", limit)

    # settings
    def get_settings(self) -> dict:
        return {r["key"]: json.loads(self._dec(r["value"])) for r in self.db.execute("SELECT key, value FROM settings")}

    def set_settings(self, values: dict):
        self.db.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(k, self._enc(json.dumps(v, ensure_ascii=False)) if k in SECRET_SETTINGS else json.dumps(v, ensure_ascii=False))
             for k, v in values.items()],
        )
        self.db.commit()

    # users and audit
    def users(self) -> list[dict]:
        return self.rows("SELECT id, login, name, role, active, created_at, last_login_at FROM users ORDER BY id")

    def user(self, user_id: int) -> dict | None:
        return self.row("SELECT * FROM users WHERE id = ?", user_id)

    def user_by_login(self, login: str) -> dict | None:
        return self.row("SELECT * FROM users WHERE login = ?", login.strip().lower())

    def add_user(self, login: str, name: str, role: str, pw_hash: str) -> int:
        cur = self.db.execute("INSERT INTO users (login, name, role, pw_hash, active, created_at) VALUES (?,?,?,?,1,?)",
                              (login.strip().lower(), name, role, pw_hash, time.time()))
        self.db.commit()
        return cur.lastrowid

    def update_user(self, user_id: int, **fields):
        self._update("users", user_id, fields)

    def log(self, user: dict | None, action: str, detail: str = ""):
        self.execute("INSERT INTO audit (ts, user_id, user_login, action, detail) VALUES (?,?,?,?,?)", time.time(),
                     user["id"] if user else None, user["login"] if user else "system", action, detail[:300])

    def audit(self, limit: int = 200, before: int = 0) -> list[dict]:
        return self.rows("SELECT * FROM audit" + (" WHERE id < ?" if before else "") + " ORDER BY id DESC LIMIT ?",
                         *([before] if before else []), min(limit, 500))

    # projects
    def projects(self) -> list[dict]:
        return self.rows("SELECT * FROM projects ORDER BY id")

    def project(self, project_id: int) -> dict | None:
        return self.row("SELECT * FROM projects WHERE id = ?", project_id)

    def add_project(self, **fields) -> int:
        fields = {k: json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS and v is not None else v
                  for k, v in {**fields, "created_at": time.time()}.items()}
        cur = self.db.execute(
            f"INSERT INTO projects ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})", tuple(fields.values()))
        self.db.commit()
        return cur.lastrowid

    def update_project(self, project_id: int, **fields):
        self._update("projects", project_id, fields)

    def delete_project(self, project_id: int):
        self.execute("DELETE FROM projects WHERE id = ?", project_id)

    def default_project(self, name: str, game_name: str, language: str, min_viewers: int, max_streams: int,
                        auto_discover: bool) -> int:
        """Create the first project from the legacy global settings and attach all existing rows to it."""
        if not self.projects():
            self.add_project(name=name, game_name=game_name, language=language, min_viewers=min_viewers,
                             max_streams=max_streams, auto_discover=int(auto_discover))
        first = self.projects()[0]["id"]
        for table in ("clips", "targets", "streamers"):
            self.db.execute(f"UPDATE {table} SET project_id = ? WHERE project_id IS NULL", (first,))
        self.db.execute("INSERT OR IGNORE INTO streamer_projects (login, project_id, list) "
                        "SELECT login, project_id, COALESCE(list, 'white') FROM streamers WHERE project_id IS NOT NULL")
        self.db.commit()
        return first

    # targets
    def targets(self, enabled_only: bool = False, project_id: int = 0) -> list[dict]:
        where = (["enabled = 1"] if enabled_only else []) + (["project_id = %d" % int(project_id)] if project_id else [])
        return self.rows("SELECT * FROM targets" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id")

    def target(self, target_id: int) -> dict | None:
        return self.row("SELECT * FROM targets WHERE id = ?", target_id)

    def add_target(self, **fields) -> int:
        fields = {**fields, "config": self._enc(json.dumps(fields.get("config") or {}, ensure_ascii=False)),
                  "created_at": time.time()}
        cur = self.db.execute(
            f"INSERT INTO targets ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})", tuple(fields.values())
        )
        self.db.commit()
        return cur.lastrowid

    def update_target(self, target_id: int, **fields):
        self._update("targets", target_id, fields)

    def delete_target(self, target_id: int):
        self.db.execute("DELETE FROM targets WHERE id = ?", (target_id,))
        self.db.commit()

    # publications
    def add_publication(self, clip_id: int, target_id: int) -> int | None:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO publications (clip_id, target_id, status, created_at) VALUES (?,?,?,?)",
            (clip_id, target_id, "queued", time.time()),
        )
        self.db.commit()
        return cur.lastrowid if cur.rowcount else None

    def update_publication(self, pub_id: int, **fields):
        self._update("publications", pub_id, fields)
        if fields.get("views") is not None:
            self.snapshot(pub_id, fields["views"])

    def snapshot(self, pub_id: int, views: int, likes=None, comments=None, shares=None):
        """A point of the views curve: kept when the number changed or the last point is an hour old."""
        now = time.time()
        last = self.row("SELECT ts, views FROM pub_stats WHERE pub_id = ? ORDER BY ts DESC LIMIT 1", pub_id)
        if last and last["views"] == views and now - last["ts"] < 3300:
            return
        self.execute("INSERT INTO pub_stats (pub_id, ts, views, likes, comments, shares) VALUES (?, ?, ?, ?, ?, ?)",
                     pub_id, now, int(views), likes, comments, shares)

    def publications(self, clip_ids: list[int]) -> list[dict]:
        if not clip_ids:
            return []
        q = ",".join("?" * len(clip_ids))
        return self.rows(f"SELECT * FROM publications WHERE clip_id IN ({q})", *clip_ids)

    # streamers
    def streamers(self, list_name: str | None = None, project_id: int = 0) -> list[dict]:
        """With a project: its members, `list` being the list the streamer has in THAT project."""
        if project_id:
            where, args = ["sp.project_id = ?"], [project_id]
            if list_name:
                where.append("sp.list = ?"); args.append(list_name)
            rows = self.rows("SELECT s.*, sp.list AS member_list FROM streamers s JOIN streamer_projects sp ON sp.login = s.login WHERE "
                             + " AND ".join(where) + " ORDER BY sp.list DESC, s.login", *args)
            return [{**{k: v for k, v in r.items() if k != "member_list"}, "list": r["member_list"]} for r in rows]
        return self.rows("SELECT * FROM streamers" + (" WHERE list = ?" if list_name else "")
                         + (" ORDER BY login" if list_name else " ORDER BY list DESC, login"), *([list_name] if list_name else []))

    def streamer(self, login: str) -> dict | None:
        return self.row("SELECT * FROM streamers WHERE login = ?", login)

    def memberships(self) -> dict[str, dict[int, str]]:
        """{login: {project_id: 'white' | 'black' | 'auto'}}: one streamer may take part in several projects."""
        out: dict[str, dict[int, str]] = {}
        for r in self.rows("SELECT login, project_id, list FROM streamer_projects"):
            out.setdefault(r["login"], {})[r["project_id"]] = r["list"]
        return out

    def set_memberships(self, login: str, items: list[tuple[int, str]]):
        """Replace the streamer's projects; the first one stays the primary (streamers.project_id / list)."""
        login = login.lower()
        self.upsert_streamer(login)
        self.db.execute("DELETE FROM streamer_projects WHERE login = ?", (login,))
        for pid, lst in items:
            self.db.execute("INSERT OR REPLACE INTO streamer_projects (login, project_id, list) VALUES (?, ?, ?)", (login, pid, lst))
        first = items[0] if items else (None, "white")
        self.db.execute("UPDATE streamers SET project_id = ?, list = ? WHERE login = ?", (first[0], first[1], login))
        self.db.commit()

    def remove_membership(self, login: str, project_id: int):
        """Leave one project; the streamer profile itself goes away with the last project."""
        login = login.lower()
        self.db.execute("DELETE FROM streamer_projects WHERE login = ? AND project_id = ?", (login, project_id))
        left = self.rows("SELECT project_id, list FROM streamer_projects WHERE login = ? ORDER BY project_id", login)
        if left:
            self.db.execute("UPDATE streamers SET project_id = ?, list = ? WHERE login = ?", (left[0]["project_id"], left[0]["list"], login))
        else:
            self.db.execute("DELETE FROM streamers WHERE login = ?", (login,))
        self.db.commit()

    def upsert_streamer(self, login: str, **fields):
        """`project_id` adds the streamer to that project (never moves it); `list` applies to that project, else to the primary one."""
        login = login.lower()
        have = self.streamer(login)
        if not have:
            self.execute("INSERT INTO streamers (login, created_at) VALUES (?, ?)", login, time.time())
            have = self.streamer(login)
        pid, lst = fields.get("project_id"), fields.get("list")
        if pid:
            known = self.row("SELECT list FROM streamer_projects WHERE login = ? AND project_id = ?", login, pid)
            self.execute("INSERT OR REPLACE INTO streamer_projects (login, project_id, list) VALUES (?, ?, ?)",
                         login, pid, lst or (known["list"] if known else None) or "white")
            if have.get("project_id"):
                fields.pop("project_id")
                if have["project_id"] != pid:
                    fields.pop("list", None)
        elif lst and have.get("project_id"):
            self.execute("UPDATE streamer_projects SET list = ? WHERE login = ? AND project_id = ?", lst, login, have["project_id"])
        if fields:
            self._update("streamers", login, fields, key="login")

    def delete_streamer(self, login: str):
        self.execute("DELETE FROM streamer_projects WHERE login = ?", login)
        self.execute("DELETE FROM streamers WHERE login = ?", login)
