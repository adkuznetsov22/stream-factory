#!/usr/bin/env python3
"""Получение refresh token для YouTube без OAuth Playground.

Запуск (нужен только Python 3, ничего ставить не надо):
    python3 youtube_token.py CLIENT_ID CLIENT_SECRET

В Google Cloud клиент должен быть типа «Desktop app» («Приложение для ПК»).
Откроется браузер: войдите в аккаунт нужного канала и разрешите доступ.
В конце скрипт напечатает refresh token: вставьте его в панель (Площадки → YouTube).
"""
import http.server
import json
import secrets
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube"]


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    client_id, client_secret = (a.strip() for a in sys.argv[1:3])
    state = secrets.token_urlsafe(16)
    result: dict = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" not in q and "error" not in q:
                self.send_response(404); self.end_headers(); return
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            ok = "code" in q and q.get("state", [""])[0] == state
            self.wfile.write(("<h2>Готово, вернитесь в терминал.</h2>" if ok else f"<h2>Ошибка: {q.get('error', ['state'])[0]}</h2>").encode())
            done.set()

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
        "access_type": "offline", "prompt": "consent", "state": state})
    print("Открываю браузер. Если не открылся, перейдите по ссылке:\n" + url + "\n")
    webbrowser.open(url)
    if not done.wait(300):
        sys.exit("Время ожидания (5 минут) вышло.")
    server.shutdown()
    if result.get("state") != state or "code" not in result:
        sys.exit(f"Google вернул ошибку: {result.get('error', 'неверный state')}")
    data = urllib.parse.urlencode({"code": result["code"], "client_id": client_id, "client_secret": client_secret,
                                   "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=data), timeout=30) as r:
            tokens = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"Обмен кода не удался: {e.read().decode()[:300]}")
    if not tokens.get("refresh_token"):
        sys.exit("Google не выдал refresh token. Откройте myaccount.google.com/permissions, удалите доступ этого приложения и запустите скрипт заново.")
    print("\nREFRESH TOKEN (вставьте в панель, никому не показывайте):\n" + tokens["refresh_token"])


if __name__ == "__main__":
    main()
