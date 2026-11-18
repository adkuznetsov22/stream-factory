import argparse
import asyncio
import logging

from .app import App
from .config import settings


def main():
    p = argparse.ArgumentParser(prog="live_clipper")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="discover streams, detect moments, render and publish clips")
    t = sub.add_parser("test", help="record one channel and render a clip from the last seconds")
    t.add_argument("login")
    t.add_argument("--record", type=int, default=60)
    t.add_argument("--clip", type=int, default=30)
    sub.add_parser("discover", help="print streams that would be recorded")
    pw = sub.add_parser("passwd", help="reset a user's password (prints a new random one if not given)")
    pw.add_argument("login")
    pw.add_argument("password", nargs="?")
    sub.add_parser("backup", help="write a consistent copy of the database to <data>/backups")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpx2", "huggingface_hub"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if args.cmd == "backup":
        from .store import Store
        print(Store(settings.data_dir / "clips.db").backup(settings.backup_keep))
        return
    if args.cmd == "passwd":
        import secrets

        from .auth import hash_password
        from .store import Store
        store = Store(settings.data_dir / "clips.db")
        user = store.user_by_login(args.login)
        if not user:
            raise SystemExit(f"нет пользователя {args.login}")
        new = args.password or secrets.token_urlsafe(10)
        store.update_user(user["id"], pw_hash=hash_password(new), active=1)
        print(f"пароль {user['login']}: {new}")
        return
    app = App(settings)
    if args.cmd == "run":
        asyncio.run(app.run())
    elif args.cmd == "test":
        asyncio.run(app.test(args.login, args.record, args.clip))
    else:
        from .discovery import discover

        async def show():
            for st in await discover(app.http, settings):
                print(f"{st.login:20} {st.viewers:>7}  {st.game}  {st.title[:60]}")

        asyncio.run(show())


if __name__ == "__main__":
    main()
