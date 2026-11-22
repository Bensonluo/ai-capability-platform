TEMPLATE := ../../template-poc-serving
FACTORY := framework kernel/base.py kernel/preprocess.py kernel/ocr.py Dockerfile

.PHONY: sync-factory test serve image

sync-factory:
	@for f in $(FACTORY); do \
		cp -r $(TEMPLATE)/$$f ./$$(dirname $$f) 2>/dev/null || cp -r $(TEMPLATE)/$$f .; \
	done
	@echo "factory synced from template"

test:
	../.venv/bin/python -m pytest test_kernel.py -q

serve: sync-factory
	KERNEL=kernel.llm_demo:LlmDemo \
	CAP_REQUEST_MODEL=schemas:LlmDemoRequest \
	CAP_RESPONSE_MODEL=schemas:LlmDemoStreamFrame \
	CAP_STREAM_REQUEST_MODEL=schemas:LlmDemoRequest \
	CAP_STREAM_METERING_DIM=token_count \
	CAP_NAME=llm-demo \
	bentoml serve service:CapabilityService --port 3002

image: sync-factory
	docker build -t cap/llm-demo:0.1.0 .
