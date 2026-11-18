.PHONY: help up down logs ps migrate preflight smoke smoke-real reset

help:
	@echo "make up          - собрать и запустить все сервисы"
	@echo "make down        - остановить"
	@echo "make ps          - статус контейнеров"
	@echo "make logs        - логи backend и worker"
	@echo "make migrate     - применить миграции БД"
	@echo "make preflight   - проверка здоровья системы"
	@echo "make smoke       - E2E без внешних ключей"
	@echo "make smoke-real  - E2E на живых YouTube/VK (.env.real_test)"
	@echo "make reset       - удалить все данные (тома)"

ps:
	docker compose ps

BASE_URL ?= http://localhost:8000

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f --tail=100 backend worker

migrate:
	docker compose exec backend alembic upgrade head

preflight:
	@curl -sf $(BASE_URL)/api/ops/health | python3 -m json.tool | head -30
	@echo ""
	@echo "--- Preflight OK check ---"
	@curl -sf $(BASE_URL)/api/ops/health | python3 -c "import sys,json; d=json.load(sys.stdin); ok=d.get('preflight',{}).get('ok'); print('PREFLIGHT:', 'OK' if ok else 'FAIL'); sys.exit(0 if ok else 1)"

smoke:
	python3 scripts/smoke_e2e.py

smoke-real:
	@if [ -f .env.real_test ]; then set -a && . ./.env.real_test && set +a; fi && python3 scripts/smoke_real_e2e.py

reset:
	@echo "WARNING: This will destroy all data (volumes)!"
	@read -p "Type 'yes' to confirm: " confirm && [ "$$confirm" = "yes" ] || exit 1
	docker compose down -v
