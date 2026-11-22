"""Find out why DeadSouls' local API does not answer: is the program running, which ports does it listen on.

Run on the computer where DeadSouls is open:   python find_deadsouls.py
Prints nothing secret. Send the whole output to the developer.
"""
import csv
import http.client
import io
import platform
import re
import socket
import subprocess

WIN = platform.system() == "Windows"


def run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30, errors="ignore").stdout
    except Exception as e:
        return f"(не удалось выполнить {cmd[0]}: {e})"


def can_connect(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def api_answers(host: str, port: int) -> str:
    try:
        conn = http.client.HTTPConnection(host, port, timeout=4)
        conn.request("GET", "/v1/health")
        r = conn.getresponse()
        body = r.read()[:120].decode(errors="ignore")
        return f"отвечает, HTTP {r.status} {body!r}"
    except Exception as e:
        return f"не отвечает ({type(e).__name__})"


def listening() -> list[tuple[str, int, str]]:
    """(address, port, process name) for every TCP listener."""
    out = []
    if WIN:
        names = {}
        for row in csv.reader(io.StringIO(run(["tasklist", "/FO", "CSV", "/NH"]))):
            if len(row) > 1 and row[1].isdigit():
                names[row[1]] = row[0]
        for line in run(["netstat", "-ano", "-p", "tcp"]).splitlines():
            m = re.match(r"\s*TCP\s+(\S+):(\d+)\s+\S+\s+LISTENING\s+(\d+)", line)
            if m:
                out.append((m.group(1), int(m.group(2)), names.get(m.group(3), f"pid {m.group(3)}")))
    else:
        for line in run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"]).splitlines()[1:]:
            parts = line.split()
            m = re.search(r"(\S+):(\d+)\s+\(LISTEN\)", line)
            if parts and m:
                out.append((m.group(1), int(m.group(2)), parts[0]))
    return out


print(f"Система: {platform.system()} {platform.release()}\n")
print("1. Порт 3311")
for host in ("127.0.0.1", "localhost", "::1"):
    print(f"   {host}:3311 — {'ПОРТ ОТКРЫТ' if can_connect(host, 3311) else 'закрыт'}")
if can_connect("127.0.0.1", 3311):
    print("   API:", api_answers("127.0.0.1", 3311), "(401 без ключа — это нормально, значит API жив)")

print("\n2. Процессы DeadSouls")
ls = listening()
dead = [x for x in ls if "dead" in x[2].lower() or "soul" in x[2].lower()]
if WIN:
    procs = [l for l in run(["tasklist", "/FO", "CSV", "/NH"]).splitlines() if re.search(r"dead|soul", l, re.I)]
else:
    procs = [l for l in run(["ps", "-A", "-o", "pid,comm"]).splitlines() if re.search(r"dead|soul", l, re.I)]
print("   запущено:" if procs else "   Процесс DeadSouls НЕ НАЙДЕН: программа закрыта или называется иначе")
for p in procs[:6]:
    print("    ", p.strip()[:110])

print("\n3. Порты, которые слушает DeadSouls")
if dead:
    for addr, port, name in dead:
        print(f"   {name}: {addr}:{port} — {api_answers('127.0.0.1', port) if addr in ('127.0.0.1', '0.0.0.0', '*') else 'другой адрес'}")
else:
    print("   ни один порт процесса с именем dead/soul не слушается")
    print("   Все локальные порты (для сравнения, первые 25):")
    for addr, port, name in sorted(ls, key=lambda x: x[1])[:25]:
        if addr in ("127.0.0.1", "[::1]", "::1"):
            print(f"     {addr}:{port} — {name}")

print("\nЧто это значит:")
print(" - 3311 открыт и API отвечает: порт в порядке, дело в ключе или лицензии")
print(" - 3311 закрыт, а процесс DeadSouls есть: в модуле TikTok на вкладке API выключен переключатель")
print(" - процесса нет: запустите DeadSouls")
print(" - слушается другой порт: пришлите этот вывод, поменяем порт в мосте")
