PY      ?= .venv/bin/python
NETLAB  := $(PY) -m netlab
CLAB    := scripts/clab.sh
COMPOSE := docker compose -f monitoring/docker-compose.yml

.PHONY: help venv images generate check-generated deploy destroy ospf-deploy ospf-destroy \
        monitoring-up monitoring-down validate drift test unit integration experiment ospf-experiment \
        versions clean-results

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

venv: ## create .venv and install dependencies
	python3 -m venv .venv && .venv/bin/pip install -q -r requirements-dev.txt

images: ## pull the pinned container images
	docker pull quay.io/frrouting/frr:10.2.1
	docker pull nicolaka/netshoot:v0.13
	docker pull ghcr.io/srl-labs/clab:0.83.0
	docker pull prom/prometheus:v3.5.0
	docker pull grafana/grafana:12.1.1

generate: ## render configs + topologies from the inventories
	$(NETLAB) -i inventory/bgp.yml generate
	$(NETLAB) -i inventory/ospf.yml generate
	python3 scripts/build_dashboard.py

check-generated: ## fail if generated files are stale
	$(NETLAB) -i inventory/bgp.yml generate --check
	$(NETLAB) -i inventory/ospf.yml generate --check

deploy: check-generated ## deploy the BGP leaf-spine lab
	$(CLAB) deploy -t labs/bgp/topology.clab.yml --reconfigure

destroy: ## tear down the BGP lab
	$(CLAB) destroy -t labs/bgp/topology.clab.yml --cleanup

ospf-deploy: check-generated ## deploy the OSPF ring lab
	$(CLAB) deploy -t labs/ospf/topology.clab.yml --reconfigure

ospf-destroy: ## tear down the OSPF lab
	$(CLAB) destroy -t labs/ospf/topology.clab.yml --cleanup

monitoring-up: ## start exporter, Prometheus (:9090) and Grafana (:3000)
	$(COMPOSE) up -d --build

monitoring-down: ## stop the monitoring stack
	$(COMPOSE) down

validate: ## validate the BGP lab against intent
	$(NETLAB) validate

drift: ## file/config/state drift report
	$(NETLAB) drift

unit: ## unit tests (no lab needed)
	$(PY) -m pytest tests/unit -q

integration: ## integration tests (labs must be running)
	$(PY) -m pytest tests/integration -q

test: unit integration ## all tests

experiment: ## BGP failure matrix (6 scenarios x 10 trials, ~31 min; needs lab + monitoring)
	$(NETLAB) experiment --trials 10 --yes

ospf-experiment: ## OSPF ring link failure, 10 trials (~6 min)
	$(NETLAB) -i inventory/ospf.yml experiment --scenarios ospf_link_down --trials 10 --yes

versions: ## print pinned image digests and tool versions
	scripts/record-versions.sh
