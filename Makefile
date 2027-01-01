UV ?= uv

.PHONY: sync sync-app sync-generator sync-backend lock \
	test test-app test-generator test-backend \
	lint lint-app lint-generator lint-backend \
	format-check format-check-app format-check-generator format-check-backend \
	run-app run-generator run-backend \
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

run-generator:
	$(UV) run --directory generator vocab-generator --help

run-backend:
	$(UV) run --directory backend uvicorn server.main:app --reload --port 8000

build-apk:
	$(UV) run flet build apk

build-aab:
	$(UV) run flet build aab
