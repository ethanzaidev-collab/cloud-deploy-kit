.PHONY: setup app lint test mutants build up up-fake smoke smoke-fake logs down clean
COMPOSE = docker compose --env-file deploy/pins.env $(if $(wildcard .env),--env-file .env)
FAKE = $(COMPOSE) -f compose.yml -f compose.fake-provider.yml
PY = .venv/bin/python
LEDGER_IMAGE = $(shell sed -n 's/^ *image: *\(amazon.dynamodb-local.*\)/\1/p' compose.yml)
TEST_LEDGER = cloud-deploy-kit-test-ledger

setup: app  ## Python environment for tests
	python3 -m venv .venv
	.venv/bin/pip install -q -r requirements/dev.txt

app:
	sh scripts/fetch_app.sh

lint:
	.venv/bin/ruff check .
	.venv/bin/ruff format --check services tests scripts
	$(COMPOSE) config -q

test: RUN = -m pytest -q $(ARGS)
mutants: RUN = scripts/mutation_check.py
test mutants: app  ## Unit, property and socket tests; or the same against code with one protection removed
	@docker rm -f $(TEST_LEDGER) > /dev/null 2>&1 || true
	@docker run -d --rm --name $(TEST_LEDGER) -p 127.0.0.1:8291:8000 $(LEDGER_IMAGE) -jar DynamoDBLocal.jar -inMemory -sharedDb -disableTelemetry > /dev/null
	@trap 'docker stop -t 1 $(TEST_LEDGER) > /dev/null' EXIT; \
	until curl -s -o /dev/null http://127.0.0.1:8291; do sleep 0.3; done; \
	KIT_TEST_LEDGER=http://127.0.0.1:8291 $(PY) $(RUN)

build:
	$(COMPOSE) build

up: build  ## The whole stack on https://localhost:8290, offline unless .env holds a key
	$(COMPOSE) up -d --wait

up-fake: build  ## The same, with a stand-in model provider and a limit of a few cents
	GATE_DAILY_LIMIT_USD=0.10 $(FAKE) up -d --wait

smoke:  ## Drive the running stack through a real browser
	KIT_STACK=offline $(PY) -m pytest -q tests/e2e

smoke-fake:
	KIT_STACK=fake $(PY) -m pytest -q tests/e2e

logs:
	$(COMPOSE) logs --no-log-prefix edge gate

down:  ## Stop everything this kit started and delete its volumes
	$(FAKE) down -v --remove-orphans --timeout 5

clean: down
	docker image rm cloud-deploy-kit-app:local cloud-deploy-kit-edge:local cloud-deploy-kit-gate:local || true
