#!/usr/bin/env bash
# Выкладка на сервер с вашего компьютера:  ./deploy/deploy.sh user@host [/opt/live-clipper] [--gpu]
# Делает бэкап базы, копирует код (без data, .env и секретов), пересобирает и перезапускает контейнеры, ждёт healthcheck.
set -euo pipefail
HOST="${1:?usage: deploy.sh user@host [dir] [--gpu]}"
APP_DIR="${2:-/opt/live-clipper}"
COMPOSE="docker compose --env-file .env -f deploy/docker-compose.prod.yml"
[ "${3:-}" = "--gpu" ] && COMPOSE="$COMPOSE -f deploy/docker-compose.gpu.yml"
cd "$(dirname "$0")/.."

ssh "$HOST" "test -f $APP_DIR/.env" || { echo "На сервере нет $APP_DIR/.env: скопируйте .env.production.example в $APP_DIR/.env и заполните (см. docs/DEPLOY.md)"; exit 1; }
if ssh "$HOST" "cd $APP_DIR && $COMPOSE ps --status running -q clipper | grep -q ."; then
  echo "→ бэкап базы перед выкладкой"
  ssh "$HOST" "cd $APP_DIR && $COMPOSE exec -T clipper python -m live_clipper backup"
fi
echo "→ проверка интерфейса (правила хуков React)"
(cd web && npm run --silent lint) || { echo "✘ линтер интерфейса нашёл ошибки: выкладка остановлена"; exit 1; }
echo "→ копирование кода"
rsync -az --delete \
  --exclude '.venv' --exclude 'data' --exclude '.env' --exclude '.env.*' --exclude 'node_modules' --exclude 'web/node_modules' \
  --exclude 'live_clipper/static/dist' --exclude '__pycache__' --exclude '.git' --exclude '*.pyc' \
  ./ "$HOST:$APP_DIR/"
echo "→ сборка образа"
ssh "$HOST" "cd $APP_DIR && $COMPOSE build"
if [ -n "${LC_SMOKE_URL:-}" ] && [ -n "${LC_SMOKE_PASSWORD:-}" ]; then
  echo "→ ждём, пока допишутся клипы в работе (до 4 минут): перезапуск выбрасывает моменты, которые собираются"
  python3 deploy/drain.py || true
fi
echo "→ запуск"
ssh "$HOST" "cd $APP_DIR && $COMPOSE up -d"
echo "→ ожидание готовности"
for i in $(seq 1 40); do
  state=$(ssh "$HOST" "cd $APP_DIR && docker inspect --format '{{.State.Health.Status}}' \$($COMPOSE ps -q clipper)" 2>/dev/null || echo starting)
  [ "$state" = healthy ] && { echo "✔ сервис работает"; ssh "$HOST" "cd $APP_DIR && $COMPOSE ps"; python3 deploy/smoke.py || { echo "✘ smoke-проверка провалена: сервис запущен, но часть панели не работает"; exit 2; }; exit 0; }
  sleep 5
done
echo "✘ сервис не стал healthy за 200 с. Логи: ssh $HOST 'cd $APP_DIR && $COMPOSE logs --tail=100 clipper'"; exit 1
