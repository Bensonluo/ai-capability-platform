.PHONY: setup venv test lint serve compose-up compose-down migrate

setup: venv
	.venv/bin/pip install -i https://mirrors.aliyun.com/pypi/simple/ -e ".[dev]"

venv:
	python3.12 -m venv .venv

test:
	.venv/bin/pytest -q

lint:
	.venv/bin/ruff check app tests
	.venv/bin/mypy app

serve:
	.venv/bin/uvicorn app.main:app --reload --port 8100

compose-up:
	docker compose up -d

compose-down:
	docker compose down

migrate:
	.venv/bin/alembic upgrade head
