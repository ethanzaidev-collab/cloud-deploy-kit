.PHONY: setup app lint test mutants build up up-full up-fake smoke smoke-fake load flood drills alerts tools scan secrets infra cost logs down clean
COMPOSE = docker compose --env-file deploy/pins.env $(if $(wildcard .env),--env-file .env)
FULL = $(COMPOSE) -f compose.yml -f compose.monitoring.yml
FAKE = $(FULL) -f compose.fake-provider.yml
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
	.venv/bin/ruff format --check services tests scripts images tools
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

up-full: build  ## The same with metrics, alerts and traces on http://localhost:8292
	$(FULL) up -d --wait

up-fake: build  ## As up-full, with a stand-in model provider and a limit of a few cents
	ARCHIVE_EVERY_S=3 GATE_DAILY_LIMIT_USD=$${GATE_DAILY_LIMIT_USD:-0.40} GATE_VISITOR_PERCENT=$${GATE_VISITOR_PERCENT:-100} $(FAKE) up -d --wait

smoke:  ## Drive the running stack through a real browser
	KIT_STACK=offline $(PY) -m pytest -q tests/e2e

smoke-fake:
	KIT_STACK=fake $(PY) -m pytest -q tests/e2e

load: build  ## Visitors and a flood, against the stack at the size it has on AWS; about ten minutes
	GATE_DAILY_LIMIT_USD=1000 GATE_VISITOR_PERCENT=100 GATE_MONTHLY_LIMIT_USD=10000 $(FAKE) -f compose.cloud-size.yml up -d --wait
	$(PY) scripts/record_visit.py
	$(PY) scripts/load_test.py $(ARGS)

flood:  ## Ten visitors and one source that floods the site, for twenty seconds, against the stack that is running
	@test -f build/load/visit.json || $(PY) scripts/record_visit.py
	$(PY) scripts/load_test.py --visitors --flood 10 --seconds 20 --now

alerts:  ## What the stand-in for a mailbox has received (up-full or up-fake)
	@docker exec cloud-deploy-kit-alert-sink python -c "import json, urllib.request as u; [print(a['at'], a['status'].ljust(8), a['name'], '-', a['summary']) for a in json.load(u.urlopen('http://127.0.0.1:8080/alerts'))]"

drills: build  ## Break the stack in eleven ways and time each recovery; about six minutes
	$(PY) scripts/drills.py $(ARGS)

tools:  ## Scanners and OpenTofu, into .tools/bin
	sh scripts/install_tools.sh

scan:  ## Known vulnerabilities and a bill of materials for each image, in build/images
	$(PY) scripts/scan_images.py

secrets:  ## Search history, files, images and logs for secrets, after checking that the search works
	$(PY) scripts/check_secrets.py --self-test
	$(PY) scripts/check_secrets.py

infra: export TF_VAR_state_passphrase = for-validation-only
infra: export TF_VAR_state_key = arn:aws:kms:eu-central-1:111122223333:key/00000000-0000-0000-0000-000000000000
infra:  ## Check the infrastructure code as far as that is possible without an account
	.tools/bin/tofu fmt -check -recursive infra
	set -e; for part in aws/bootstrap aws/site azure; do (cd infra/$$part && $(CURDIR)/.tools/bin/tofu init -backend=false -input=false -no-color > /dev/null && $(CURDIR)/.tools/bin/tofu validate -no-color); done
	cd infra/aws/site && ../../../.tools/bin/tofu test -no-color
	.tools/bin/tflint --recursive --config $(CURDIR)/.tflint.hcl
	test -x .tools/checkov/bin/checkov || (python3 -m venv .tools/checkov && .tools/checkov/bin/pip install -q --only-binary=:all: checkov==3.4.17)
	.tools/checkov/bin/checkov -d infra --quiet --compact --framework terraform
	.tools/bin/actionlint

cost:  ## Monthly cost of the site, item by item, from the public price list
	$(PY) scripts/estimate_cost.py

logs:
	$(COMPOSE) logs --no-log-prefix edge gate

down:  ## Stop everything this kit started and delete its volumes
	$(FAKE) down -v --remove-orphans --timeout 5

clean: down
	docker image rm cloud-deploy-kit-app:local cloud-deploy-kit-edge:local cloud-deploy-kit-gate:local cloud-deploy-kit-archive:local || true
