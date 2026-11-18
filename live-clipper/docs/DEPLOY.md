# Запуск на сервере

Нужно: сервер с Ubuntu 22.04 или 24.04, домен, 30 минут. Схема: `Caddy` (HTTPS) → `Live Clipper` (панель + запись + рендер) в Docker, данные в `./data`.

## 1. Сервер

| Режим | Минимум | Когда |
|---|---|---|
| CPU | 8 ядер, 16 ГБ RAM, 200 ГБ SSD, канал 100 Мбит/с | пилот, 3–5 стримов |
| GPU | NVIDIA L4 / RTX 4090 + 16 ядер, 32 ГБ RAM, 500 ГБ NVMe, 300 Мбит/с | 20+ стримов, субтитры без ошибок |

Один стрим 720p60 — около 5 Мбит/с входящего трафика и около 2 ГБ диска в час в буфере.

Домен: создайте A-запись `clipper.ваш-домен.ru` → IP сервера.

## 2. Подготовка сервера (один раз)

```bash
scp deploy/server_setup.sh root@IP:/root/ && ssh root@IP 'bash /root/server_setup.sh /opt/live-clipper'
```
Ставит Docker, открывает только порты 22, 80, 443.

## 3. Настройка

```bash
ssh root@IP
cd /opt/live-clipper
nano .env        # возьмите за основу .env.production.example
```
Обязательно: `LC_DOMAIN`, `LC_ADMIN_PASSWORD`, `LC_SECRET_KEY` (`openssl rand -base64 48`).
**Сохраните `LC_SECRET_KEY` в менеджере паролей отдельно от бэкапов**: без него ключи площадок из бэкапа не расшифровать.

Для GPU добавьте в `.env`: `LC_VIDEO_ENCODER=h264_nvenc`, `LC_WHISPER_DEVICE=cuda`, `LC_WHISPER_COMPUTE_TYPE=float16`, `LC_WHISPER_MODEL=large-v3` и выкладывайте с флагом `--gpu`.

## 4. Выкладка (с вашего компьютера)

```bash
./deploy/deploy.sh root@IP /opt/live-clipper          # CPU
./deploy/deploy.sh root@IP /opt/live-clipper --gpu    # GPU
```
Скрипт делает бэкап базы, копирует код, пересобирает контейнеры и ждёт, пока сервис станет `healthy`. Повторный запуск = обновление.

Откройте `https://clipper.ваш-домен.ru`, логин `admin`, пароль из `.env`. Сразу смените пароль («Сменить пароль» в левом меню) и заведите сотрудников («Команда»).

## 5. Первичная настройка в панели

1. **Проекты**: проверьте игру/категорию, язык, минимум зрителей.
2. **Стримеры**: белый список (кого писать всегда), чёрный (никогда), вебка.
3. **Настройки**: ключ OpenRouter (ИИ-судья). Без него клипы не публикуются автоматически.
4. **Площадки**: Telegram / VK / YouTube → «Проверить права» → «Тестовый пост» → включить. Инструкции по каждому типу — на самой странице.
5. **Здоровье**: привяжите оповещения в личку Telegram.

Подробнее про подключение нового проекта и клиента: `docs/ONBOARDING.md`. Регламент модератора: `docs/MODERATOR.md`.

## Обслуживание

| Что | Команда (из `/opt/live-clipper`) |
|---|---|
| Статус | `docker compose --env-file .env -f deploy/docker-compose.prod.yml ps` |
| Логи | `docker compose --env-file .env -f deploy/docker-compose.prod.yml logs -f --tail=100 clipper` |
| Перезапуск | `docker compose --env-file .env -f deploy/docker-compose.prod.yml restart clipper` |
| Бэкап вручную | `docker compose --env-file .env -f deploy/docker-compose.prod.yml exec clipper python -m live_clipper backup` |
| Восстановление | `./deploy/restore.sh data/backups/clips-ГГГГММДД-ЧЧММСС.db` |
| Сброс пароля | `docker compose --env-file .env -f deploy/docker-compose.prod.yml exec clipper python -m live_clipper passwd admin` |

Бэкап базы делается сам каждые 12 часов в `data/backups` (хранятся последние 14). **Раз в сутки копируйте `data/backups` на другой сервер или в облако**: при потере диска пропадут и бэкапы. Видео и исходники автоматически удаляются через 6–72 часа и в бэкап не входят.

## Если что-то пошло не так

| Симптом | Что делать |
|---|---|
| Сайт не открывается, браузер ругается на сертификат | Проверьте A-запись домена и что порты 80/443 открыты; логи `caddy`: `... logs caddy` |
| Не пускает | Пароль из `LC_ADMIN_PASSWORD` действует только при первом запуске. Сброс владельцем в «Команда». Если доступа нет: `docker compose --env-file .env -f deploy/docker-compose.prod.yml exec clipper python -m live_clipper passwd admin` (выведет новый пароль) |
| Клипы не собираются | «Здоровье»: диск, ошибки; логи `clipper` |
| Публикация не идёт | «Площадки»: у площадки должно быть «права проверены» и «включена»; проверьте паузу публикации и лимиты |
| Диск заканчивается | Уменьшите `retention_*` в «Настройки», проверьте число стримов |
