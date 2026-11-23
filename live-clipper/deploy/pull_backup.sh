#!/usr/bin/env bash
# Копирует самый свежий бэкап базы с сервера на этот компьютер (бэкапы на самом сервере не защищают от потери сервера).
# Запускайте вручную или по расписанию (cron / launchd):  ./deploy/pull_backup.sh [ssh-алиас] [папка]
# В базе лежат токены площадок и хэши паролей: храните папку так же бережно, как .env. Токены внутри зашифрованы ключом сервиса.
set -euo pipefail
HOST="${1:-live-clipper}"
DEST="${2:-$HOME/live-clipper-backups}"
mkdir -p "$DEST"
LATEST=$(ssh "$HOST" 'ls -1t /opt/live-clipper/data/backups/clips-*.db | head -1')
[ -n "$LATEST" ] || { echo "на сервере нет бэкапов"; exit 1; }
scp -q "$HOST:$LATEST" "$DEST/"
SECRET=$(ssh "$HOST" 'test -f /opt/live-clipper/data/secret.key && echo yes || echo no')
echo "скопировано: $DEST/$(basename "$LATEST")"
[ "$SECRET" = yes ] && echo "ВАЖНО: без ключа шифрования (data/secret.key или LC_SECRET_KEY из .env на сервере) токены площадок из бэкапа не прочитать. Сохраните ключ отдельно."
find "$DEST" -name 'clips-*.db' -mtime +14 -delete
