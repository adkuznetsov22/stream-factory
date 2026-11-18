#!/usr/bin/env bash
# Восстановление базы из бэкапа НА СЕРВЕРЕ:  ./deploy/restore.sh data/backups/clips-YYYYMMDD-HHMMSS.db
set -euo pipefail
BACKUP="${1:?укажите файл бэкапа из data/backups}"
cd "$(dirname "$0")/.."
COMPOSE="docker compose --env-file .env -f deploy/docker-compose.prod.yml"
read -r -p "Заменить текущую базу копией $BACKUP? Текущая сохранится как data/clips.db.before-restore (yes/no): " ok
[ "$ok" = yes ] || exit 1
$COMPOSE stop clipper
cp data/clips.db "data/clips.db.before-restore" 2>/dev/null || true
cp "$BACKUP" data/clips.db
rm -f data/clips.db-wal data/clips.db-shm
$COMPOSE start clipper
echo "База восстановлена. Ключ шифрования (LC_SECRET_KEY или data/secret.key) должен быть тем же, что при создании бэкапа."
