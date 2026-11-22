TEMPLATE := ../../template-poc-serving
FACTORY := framework kernel/base.py kernel/preprocess.py kernel/ocr.py Dockerfile

.PHONY: sync-factory test serve image

# 工厂外壳与模板同源:构建前同步(模板升级 → 全部能力一次性吃到)
sync-factory:
	@for f in $(FACTORY); do \
		cp -r $(TEMPLATE)/$$f ./$$(dirname $$f) 2>/dev/null || cp -r $(TEMPLATE)/$$f .; \
	done
	@echo "factory synced from template"

test: sync-factory
	../.venv/bin/python -m pytest test_kernel.py -q

serve: sync-factory
	KERNEL=kernel.asr_demo:Detect \
	CAP_REQUEST_MODEL=schemas:DetectRequest \
	CAP_RESPONSE_MODEL=schemas:DetectResponse \
	CAP_NAME=asr-demo \
	bentoml serve service:CapabilityService --port 3000

image: sync-factory
	docker build -t cap/asr-demo:0.1.0 .
