export DATABASE_URL ?= postgresql://app:app-dev-only@127.0.0.1:55224/app
PY = ./venv/bin/python
BASE = http://127.0.0.1:8224

bootstrap:      ## local virtualenv + database container
	python3 -m venv venv && ./venv/bin/pip install -q -r requirements-dev.txt
	docker compose up -d db
seed:           ## migrate and load the synthetic world (no-op if already seeded)
	$(PY) -m el.seed --if-empty
dev:            ## API with reload on :8224, jobs run by a local worker
	($(PY) -m core.jobs el.api &) && $(PY) -m uvicorn el.api:app --reload --port 8224
test:
	$(PY) -m pytest --cov=el --cov=core --cov-report=term-missing
demo:           ## the full stack in Docker, then the demo scenario against it
	docker compose up --build -d --wait && $(PY) -m core.scenario $(BASE)
load-test:      ## run `make demo` first
	$(PY) -m core.loadtest $(BASE) county-election_director-demo 32 10 "GET /v1/public/wait-times" "GET /v1/polling-places/a1e2c7ac-05f4-555f-867a-51dccf234abe/status" "GET /v1/polling-places/120e9827-749f-57cd-aec3-46bcad1c10be/status" 
reset:          ## drop all data (volume included)
	docker compose down -v
.PHONY: bootstrap seed dev test demo load-test reset
