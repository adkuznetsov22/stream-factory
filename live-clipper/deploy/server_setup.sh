#!/usr/bin/env bash
# Разовая подготовка чистого Ubuntu 22.04/24.04 (запуск от root): Docker, firewall, каталог проекта.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "запустите от root: sudo bash $0"; exit 1; }
APP_DIR="${1:-/opt/live-clipper}"
apt-get update -y
apt-get install -y --no-install-recommends docker.io docker-compose-v2 rsync ufw curl ca-certificates
systemctl enable --now docker
ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp
ufw --force enable
mkdir -p "$APP_DIR/data"
echo "Готово. Каталог: $APP_DIR"
echo "Дальше с вашего компьютера: ./deploy/deploy.sh root@<IP-сервера> $APP_DIR"
