# Stream Factory

Фабрика коротких видео: собирает ролики из YouTube / VK / TikTok / Instagram, оценивает «виральность», даёт отмодерировать, обрабатывает (ffmpeg, Whisper) и готовит к публикации — автоматически или вручную (Export Package).

**Стек:** FastAPI + SQLAlchemy/Alembic, Celery + Redis, PostgreSQL 16, Next.js (App Router), Docker Compose.

## Быстрый старт

Нужны Docker и `make`.

```bash
cp .env.example .env     # впишите ADMIN_PASSWORD и нужные ключи
make up                  # сборка и запуск всех сервисов
make migrate             # миграции БД (backend также делает это при старте)
make smoke               # проверка: полный пайплайн на тестовом видео, без внешних ключей
```

| Что | Адрес |
|---|---|
| Веб-интерфейс | http://localhost:3000 |
| API + Swagger | http://localhost:8000/docs |
| Health | http://localhost:8000/ping, `/api/ops/health` |

Все команды: `make help`.

## Как пользоваться

1. **Аккаунты** — добавьте соцсети-источники и площадки публикации.
2. **Проекты** — источники, куда публиковать (destinations), пресет обработки, лимиты и план публикаций.
3. **Лента / Модерация** — одобряйте кандидатов (есть массовые действия и хоткеи) или включите Auto-Approve.
4. **Очередь** — следите за задачами: пауза, возобновление, отмена, повтор публикации. Страница задачи показывает кандидата, метрики и результат публикации.
5. **Ready for publish** — задача после обработки ждёт подтверждения. Скачайте файл / Export Package и опубликуйте вручную, либо подтвердите автопубликацию.
6. **Аналитика и Ops** — скоринг vs реальные просмотры, здоровье системы, bulk-управление очередями.

## Структура репозитория

```
backend/            FastAPI-приложение (app/), миграции (alembic/)
  app/routes_*.py     HTTP-роуты
  app/services/       бизнес-логика: пайплайн, публикация, планировщики, дедупликация
  app/integrations/   клиенты YouTube / VK / Apify
  app/worker/         Celery (очередь pipeline)
frontend/           Next.js: страницы в src/app (dashboard, projects, queue, presets, moderation, analytics, ops)
scripts/            smoke_e2e.py, smoke_real_e2e.py
data/               артефакты задач (в git не попадают, кроме sample.mp4)
docs/ARCHITECTURE.md  устройство системы
```

## Конфигурация

Все настройки — переменные окружения (`.env`), полный список в `backend/app/settings.py`. Шаблон: `.env.example`. `.env` и `.env.real_test` в git не коммитятся.

## Тесты на живых данных

```bash
cp .env.real_test.example .env.real_test   # токены, REAL_TEST_* и т.д.
make smoke-real                            # YouTube + VK: реальный сбор → approve → обработка
```

Скрипт сам создаёт VK-аккаунт и destination, если они не заданы (логин источника: `REAL_TEST_VK_SOURCE_LOGIN`).

## Разработка

- Логи: `make logs`. Сброс данных (удаляет тома!): `make reset`.
- Frontend: `cd frontend && npm ci && npm run dev` (типы API: `npm run gen:api`, проверка: `npm run typecheck`).
- Backend: `cd backend && pip install -e .`, `alembic upgrade head`, `uvicorn app.main:app --reload`.
- FFmpeg, ffprobe и yt-dlp уже в образе backend.
- Артефакты задачи: `data/tasks/<id>/` (raw, ready, final, preview, thumb, captions), отдаются по `/files/tasks/<id>/...`.
