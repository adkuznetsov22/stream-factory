# Архитектура Stream Factory

## Компоненты
- **backend** (FastAPI) — REST API, планировщики (single-leader через Postgres advisory locks), watchdog.
- **worker** (Celery, очередь `pipeline`) — выполняет шаги пайплайна. Redis-семафоры ограничивают параллельность ffmpeg и Whisper, у шагов есть таймауты.
- **db** (PostgreSQL 16) — данные; **redis** — брокер Celery и семафоры.
- **frontend** (Next.js) — UI; проксирует API на `BACKEND_URL`.
- **data/** — общий том `./data` ↔ `/data`: артефакты задач `tasks/<id>/`.

## Жизненный цикл
```
Источники (YouTube/VK/TikTok/Instagram) → sync → кандидаты
  → скоринг (virality, DuplicateGuard + SimHash, topic/diversity guard)
  → модерация или Auto-Approve (дневные лимиты, DecisionLog)
  → PublishTask → пайплайн (download → ffmpeg → whisper → export profile)
  → ready_for_publish (MVP gate)
  → ручной экспорт (Export Package)  |  P01_PUBLISH через PublisherAdapter
  → метрики опубликованного видео → аналитика скоринга
```

## Надёжность
Pause/resume/cancel с revoke Celery-задач, retry с backoff (fatal vs retryable), идемпотентная публикация, watchdog зависших задач, `visibility_timeout`, бэкапы БД (`services/backup.py`), preflight-проверка `/api/ops/health`.

## Backend
`app/routes_*.py` — API; `app/services/` — логика (`pipeline_executor`, `publisher_adapter`, `auto_*_service`, `scheduler`, `watchdog_service`, `virality`, `dedupe`/`simhash`); `app/integrations/` — внешние API; `app/worker/` — Celery; `alembic/` — миграции.

## Конфигурация
Переменные окружения, см. `backend/app/settings.py` и `.env.example`. В `APP_ENV` ≠ `dev` ops-эндпоинты требуют `OPS_API_KEY`.

## Тестирование
- `make smoke` — пайплайн на `data/sample.mp4` с пресетом SMOKE_MIN, без ключей.
- `make smoke-real` — реальные YouTube и VK.
