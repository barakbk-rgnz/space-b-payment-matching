.PHONY: install db demo test evaluate
ENV = set -a; . ./.env; set +a;

install:
	python3 -m venv .venv && .venv/bin/pip install -q -e ".[dev]"
	test -f .env || cp .env.example .env
db:
	docker compose up -d --wait db 2>/dev/null || docker compose up -d db
demo: ## fill the database and open http://127.0.0.1:8000 (access key: demo)
	$(ENV) .venv/bin/python -m cashapp seed && .venv/bin/python -m cashapp serve
test:
	$(ENV) .venv/bin/pytest -q
evaluate: ## about 10 minutes
	$(ENV) .venv/bin/python -m cashapp evaluate
