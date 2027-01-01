UV ?= uv
DEV_PORT ?= 8552

.PHONY: sync sync-app sync-generator sync-backend lock \
	test test-app test-generator test-backend \
	lint lint-app lint-generator lint-backend \
	format-check format-check-app format-check-generator format-check-backend \
	dev run-app run-backend \
	build-apk build-aab

sync: sync-app sync-generator sync-backend

sync-app:
	$(UV) sync

sync-generator:
	$(UV) sync --directory generator

sync-backend:
	$(UV) sync --directory backend

lock:
	$(UV) lock
	$(UV) lock --directory generator
	$(UV) lock --directory backend

test: test-app test-generator test-backend

test-app:
	$(UV) run pytest

test-generator:
	$(UV) run --directory generator pytest

test-backend:
	$(UV) run --directory backend pytest

lint: lint-app lint-generator lint-backend

lint-app:
	$(UV) run ruff check app tests/app

lint-generator:
	$(UV) run --directory generator ruff check vocab_generator ../tests/generator

lint-backend:
	$(UV) run --directory backend ruff check server ../tests/backend

format-check: format-check-app format-check-generator format-check-backend

format-check-app:
	$(UV) run ruff format --check app tests/app

format-check-generator:
	$(UV) run --directory generator ruff format --check vocab_generator ../tests/generator

format-check-backend:
	$(UV) run --directory backend ruff format --check server ../tests/backend

run-app:
	$(UV) run flet run app/main.py

dev:
	@command -v lsof >/dev/null || { echo "lsof is required to find processes listening on port $(DEV_PORT)"; exit 1; }
	@pids="$$(lsof -tiTCP:$(DEV_PORT) -sTCP:LISTEN)"; \
	if [ -n "$$pids" ]; then \
		for pid in $$pids; do \
			echo "Stopping PID $$pid listening on TCP port $(DEV_PORT)"; \
			kill "$$pid" || exit 1; \
		done; \
		for attempt in 1 2 3 4 5; do \
			[ -z "$$(lsof -tiTCP:$(DEV_PORT) -sTCP:LISTEN)" ] && break; \
			sleep 1; \
		done; \
	fi; \
	if [ -n "$$(lsof -tiTCP:$(DEV_PORT) -sTCP:LISTEN)" ]; then \
		echo "Port $(DEV_PORT) is still occupied"; exit 1; \
	fi
	$(UV) run flet run --android --port $(DEV_PORT) app/main.py

run-backend:
	$(UV) run --directory backend uvicorn server.main:app --reload --port 8000

build-apk:
	$(UV) run flet build apk

build-aab:
	$(UV) run flet build aab
