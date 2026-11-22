# Capability factory template - common commands
PY := .venv/bin/python
PORT ?= 3000

.PHONY: venv serve test eval loadtest replay build-image

venv:
	python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt

serve:            ## serve locally on :3000 (docs at /docs.json)
	$(PY) -m bentoml serve service:CapabilityService --port $(PORT)

test:             ## unit tests (incl. architecture guard)
	$(PY) -m pytest tests -q

eval:             ## eval regression gate (accuracy >= POC baseline)
	$(PY) evals/run_eval.py

eval-baseline:    ## update baseline after an intentional improvement
	$(PY) evals/run_eval.py --update-baseline

eval-generate:    ## generate a sample dataset (first run)
	$(PY) evals/run_eval.py --generate 32 --update-baseline

loadtest:         ## smoke load test (use k6/locust for acceptance)
	$(PY) tools/loadtest.py --url http://127.0.0.1:$(PORT)/predict --concurrency 8 --duration 10

replay:           ## replay the latest day of recordings
	$(PY) tools/replay.py --records $$(ls recordings/records-*.jsonl | tail -1) --url http://127.0.0.1:$(PORT)/predict

bento:            ## build a Bento package
	$(PY) -m bentoml build

build-image:      ## build the OCI image; update deploy/k8s.yaml
	$(PY) -m bentoml build && $(PY) -m bentoml containerize cv-detector-demo:latest
