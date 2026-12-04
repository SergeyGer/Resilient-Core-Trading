SHELL := /bin/bash
MVN ?= mvn
PYTHON ?= python3
COMPOSE_CORE := deploy/compose/docker-compose.core.yml
ENGINE_JAR := services/engine/target/resilient-engine.jar
CONSOLE_JAR := services/console/target/resilient-console.jar
ORACLE_JAR := tests/oracle/target/resilient-oracle.jar
JOURNAL_TEST_URL ?= jdbc:postgresql://127.0.0.1:55432/resilient
export JOURNAL_TEST_URL

.PHONY: help bench up-v2 offline-verify build test test-unit test-integration up-core down demo verify chaos-test console reset-demo clean

help: ## Show the available commands
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

build: ## Compile and package the engine, console and oracle jars
	$(MVN) -B -q -DskipTests package

test: build ## Run unit, property and oracle tests plus the verifier and docs gates
	$(MVN) -B test
	$(PYTHON) -m unittest discover -s tests/verification -p 'test_*.py' -v
	$(PYTHON) tests/verification/negative_controls.py
	$(PYTHON) scripts/check_docs.py

test-integration: build ## Run the PostgreSQL journal integration suite (requires the core profile)
	$(MVN) -B -pl services/engine test -Dtest=JournalEngineIntegrationTest

up-infra: build ## Start the core Compose infrastructure without host services (certification driver owns the hosts)
	@docker compose -f deploy/compose/docker-compose.core.yml up -d --wait

up-core: build ## Start the minimal core profile, apply migrations and wait for readiness
	docker compose -f $(COMPOSE_CORE) up -d --wait
	java -jar $(ENGINE_JAR) migrate

down: ## Stop services and keep evidence and persistent volumes
	docker compose -f $(COMPOSE_CORE) down

demo: up-core ## Run the scripted acceptance fixtures in fresh demo namespaces
	$(PYTHON) scripts/demo.py

verify: ## Verify the current run (or RUN_ID=<id>) and print the verdict
	$(PYTHON) scripts/verify.py $(if $(RUN_ID),--run $(RUN_ID),)

chaos-test: up-core ## Run the v0.1 core failure matrix (F01, F02, F04, F10, F11)
	$(PYTHON) scripts/chaos_core.py

demo-v1: up-v1 ## Run the v1.0 acceptance trade through the gateway into ClickHouse
	$(PYTHON) scripts/demo_v1.py

chaos-v1: up-v1 ## Run the v1.0 failure matrix (F06, F07, F08, F09 Kafka/ingress)
	$(PYTHON) scripts/chaos_v1.py

certify-v1: up-infra ## Run the certification-grade measurement and grading driver
	@python3 scripts/certify.py --profile host-class

host-budget: ## Validate the 64 GiB laptop partition and measure the WAL flush tail
	@python3 scripts/host_budget.py

certify-laptop: ## Certify the candidate on the 64 GiB laptop profile (host report + full run)
	@python3 scripts/host_budget.py --json --out host-report.json
	@python3 scripts/certify.py --profile performance

bench-v1: up-v1 ## Record durable-reply throughput and latency actuals on this host
	$(PYTHON) scripts/bench.py

host-cleanup: ## List stale project Java processes; use --apply to terminate them and free journal backends
	$(PYTHON) scripts/host_cleanup.py --apply

record-preflight: ## Check the recording host before starting OBS (toolchain, stack, console, OBS)
	$(PYTHON) scripts/record_preflight.py

demo-recording: ## Interactive operator-console walkthrough for the OBS demo recording
	$(PYTHON) scripts/demo_recording.py --tag v1.4.0 --open-console

social-preview: ## Render the three social-preview options (choose with --finalize a|b|c)
	$(PYTHON) scripts/social_preview.py

wp03-faults: ## WP03 group-commit fault evidence: barrier, slow flush, queue full, promotion
	$(PYTHON) scripts/wp03_batch_faults.py

wp02-f08: ## WP02 F08 limit case: missing limit, incomplete verdict, restore and replay
	$(PYTHON) scripts/wp02_f08_limit.py

wp02-faults: ## WP02 combined F03/F07 evidence: lost reply, failover and exact sink boundary
	$(PYTHON) scripts/wp02_combined_f03_f07.py

wp02-negative-controls: ## WP02 negative controls: verifier must reject wrong money and swapped sells
	$(PYTHON) scripts/wp02_negative_controls.py

identity-report: ## Show the retained-session command identity migration report (WP02 evidence)
	$(PYTHON) scripts/idempotency_report.py

ml-v1: up-v1 ## Run the v1.1 Sentinel gate: ML01, ML02 and the v1 regression in both modes
	$(PYTHON) scripts/ml_v1.py

v2-index: ## Build the local runbook/ADR embedding index for the assistant
	$(PYTHON) scripts/build_runbook_index.py

v2-up: ## Start the offline telemetry and assistant profile
	docker compose -f deploy/v2/docker-compose.v2.yml up -d --build

v2-down: ## Stop the v2 profile
	docker compose -f deploy/v2/docker-compose.v2.yml down -v --remove-orphans
	docker compose -f deploy/v2/docker-compose.v2.yml -f deploy/v2/docker-compose.v2-offline.yml down -v --remove-orphans

bench: bench-v1 ## Alias: benchmark protocol actuals (same as bench-v1)
up-v2: v2-up ## Alias: start the offline assistant profile (same as v2-up)
offline-verify: v2-gate ## Alias: offline incident verification with outbound denial
v2-gate: v2-index ## Run the v2.0 assistant gate: AI01 correctness, AI02 timing, AI03 offline isolation
	$(PYTHON) scripts/v2_gate.py

console-v1: ## Print the operator console URL (start the stack with make up-v1)
	@echo "http://127.0.0.1:18080/"

demo-recovery: up-core ## Run the v0.2 lost-reply acceptance trade and RTO trials
	$(PYTHON) scripts/demo_v02.py

chaos-recovery: up-core ## Run the v0.2 failure matrix (F03, F05, F09 database part)
	$(PYTHON) scripts/chaos_v02.py

up-v1: build ## Start the v1.0 analytical profile (Kafka, Schema Registry, ClickHouse, Connect, relay, streams)
	$(PYTHON) scripts/v1_admin.py up

down-v1: ## Stop the v1.0 host processes and Compose stack
	$(PYTHON) scripts/v1_admin.py down

status-v1: ## Print the v1.0 stack status
	$(PYTHON) scripts/v1_admin.py status

reset-v1: ## Recreate the analytical namespace for a fresh acceptance run
	$(PYTHON) scripts/v1_admin.py reset

console: build ## Serve the read-only operator view on loopback
	java -jar $(CONSOLE_JAR) --session fx1 --port 8080

reset-demo: ## Reset the identified demo namespace before a fresh run
	java -jar $(ENGINE_JAR) reset --session fx1

clean: ## Remove build outputs and generated run evidence
	$(MVN) -B -q clean
	rm -rf runs
