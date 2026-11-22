# cv-order-recognizer

Receipt recognition capability: upload a receipt image, get structured fields
(order number, date, vendor, paid amount) with normalized bounding boxes.

## Layout

| Layer | Files | Owner |
|---|---|---|
| Kernel (accuracy) | `kernel/order_recognizer.py`, `schemas.py`, `test_kernel.py`, `eval/` | kernel team |
| Shell (reliability) | `service.py`, `framework/`, `Dockerfile` | factory (synced via `make sync-factory`) |

## Commands

```bash
make test        # unit tests + eval smoke
make serve       # serve locally on :3000
make image       # build the OCI image
python tools/gen_receipts.py   # regenerate the synthetic golden set
```

## Notes

- Real algorithm since 0.2.0: RapidOCR (PP-OCRv4, CPU) + rule engine; models
  bundled in the image, works offline.
- Dynamic batching enabled (`supports_batch=true`), thread-pool parallel.
- Eval: field-level accuracy on the synthetic golden set (~95.8%), see
  `eval/baseline.json`.
