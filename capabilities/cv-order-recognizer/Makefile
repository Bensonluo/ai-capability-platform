TEMPLATE := ../../template-poc-serving
FACTORY := framework kernel/base.py kernel/preprocess.py kernel/ocr.py Dockerfile

.PHONY: sync-factory test build serve image

# 工厂外壳与模板同源：构建前同步（模板升级 → 全部能力一次性吃到）
sync-factory:
	@for f in $(FACTORY); do \
		cp -r $(TEMPLATE)/$$f ./$$(dirname $$f) 2>/dev/null || cp -r $(TEMPLATE)/$$f .; \
	done
	@echo "factory synced from template"

test: sync-factory
	../capabilities/.venv/bin/pytest test_kernel.py -q 2>/dev/null \
		|| ../../services/control-plane/.venv/bin/pytest test_kernel.py -q

build: sync-factory
	bentoml build

serve: sync-factory
	KERNEL=kernel.order_recognizer:OrderRecognizer \
	CAP_REQUEST_MODEL=schemas:OrderRecognizeRequest \
	CAP_RESPONSE_MODEL=schemas:OrderRecognizeResponse \
	CAP_NAME=cv-order-recognizer \
	bentoml serve service:CapabilityService --port 3000

image: sync-factory
	docker build -t cap-cv-order-recognizer:dev .
