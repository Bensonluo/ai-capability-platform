TEMPLATE := ../../template-poc-serving
# service.py 不进同步清单:本能力的 METERING_EXTRACTORS(page_count)是定制件
FACTORY := framework kernel/base.py kernel/preprocess.py kernel/ocr.py Dockerfile

.PHONY: sync-factory test serve image samples

sync-factory:
	@for f in $(FACTORY); do \
		cp -r $(TEMPLATE)/$$f ./$$(dirname $$f) 2>/dev/null || cp -r $(TEMPLATE)/$$f .; \
	done
	@echo "factory synced from template"

samples:
	../.venv/bin/python tools/gen_samples.py --n 6

test:
	../.venv/bin/pytest test_kernel.py -q

serve: sync-factory
	KERNEL=kernel.doc_extractor:DocExtractor \
	CAP_REQUEST_MODEL=schemas:DocExtractRequest \
	CAP_RESPONSE_MODEL=schemas:DocExtractResponse \
	CAP_NAME=doc-extractor \
	bentoml serve service:CapabilityService --port 3001

image: sync-factory
	docker build -t cap/doc-extractor:0.1.0 .
