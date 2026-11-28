# Deployment (Kubernetes)

> Outline flow. Refine against the real environment (ports / storage class /
> registry) on the target server.

## Prerequisites

- Kubernetes cluster access (working `kubectl`)
- Docker (image builds), kubectl, helm 3.x
- A free NodePort for the gateway (30080 used as example below)

## Steps

1. **Secrets**: copy `deploy/05-secrets.example.yaml` to `deploy/05-secrets.yaml`
   and fill in database password / Fernet key / service token / admin password.
2. **Third-party components** (helm):
   ```bash
   helm repo add apisix https://charts.apiseven.com
   helm install apisix apisix/apisix -n cap-platform -f deploy/40-apisix-values.yaml
   helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
   helm install kps prometheus-community/kube-prometheus-stack -n cap-observability --create-namespace -f deploy/70-kube-prometheus.yaml
   ```
3. **Platform components** (apply in order):
   ```bash
   kubectl apply -f deploy/00-namespace.yaml
   kubectl apply -f deploy/05-secrets.yaml
   kubectl apply -f deploy/10-postgres.yaml -f deploy/11-redis.yaml
   kubectl apply -f deploy/20-control-plane.yaml      # includes migration Job
   kubectl apply -f deploy/30-portal.yaml
   kubectl apply -f deploy/42-apisix-global-rule.yaml -f deploy/45-portal-route.yaml
   kubectl apply -f deploy/50-cv-order-recognizer.yaml -f deploy/55-doc-extractor.yaml -f deploy/56-llm-demo.yaml
   kubectl apply -f deploy/71-servicemonitors.yaml -f deploy/73-alerts.yaml -f deploy/75-hpa.yaml
   ```
4. **Images**: build locally and push to a registry (update image fields in the
   manifests), or build on the node and import. Dockerfiles for all services
   and capabilities live in their own directories.
5. **Capability registration**: once images are ready, follow step 5 of
   `docs/onboarding.md` (control plane address = in-cluster Service
   `control-plane:8100`).

## Verification

```bash
kubectl -n cap-platform get pods                        # all Running
kubectl -n cap-platform logs job/control-plane-migrate  # migrations applied
curl http://<node-ip>:30080/api/v1/auth/me              # 401 = gateway + auth working
```

Portal: open the NodePort (routed through APISIX at `/`), sign in with the
admin password from 05-secrets.

## Notes

- Platform components request no GPU (CPU inference); no conflict with other
  GPU workloads in the cluster
- Before production: PostgreSQL backup strategy, TLS at the gateway, registry
  address backfill

## GPU card discipline (mixed 4-GPU server)

The server co-hosts LLM serving, the gateway and platform workloads. Rules
that keep them from stepping on each other:

- **Pin cards per workload.** Each GPU capability gets one Deployment per
  card with an explicit `CUDA_VISIBLE_DEVICES` env (e.g. card 0 for the CV
  service, cards 1-3 for the LLM service). Do not rely on the scheduler to
  pick cards on a mixed node.
- **One capability backend per card.** Register `k8s_service` backends with
  `max_concurrency=1` (2 when VRAM headroom allows). The async worker enforces
  this at claim time — a card never receives more than its limit, which is
  the primary OOM guard. A second card = one more Deployment + one more
  backend row; no code change.
- **No HPA on GPU workloads** (see `deploy/75-hpa.yaml` header). Autoscaled
  GPU pods fight for cards; scale by adding backend rows instead.
- GPU observability: DCGM exporter (`deploy/76-dcgm-exporter.yaml`) feeds
  VRAM/utilization/temperature into Prometheus; the Grafana dashboard
  (`deploy/72-grafana-dashboards.yaml`, sidecar-loaded) shows gateway traffic,
  async queue depth and GPU panels together.
- Queue backlog alert: `AsyncTaskQueueBacklog` fires when the oldest pending
  task waits > 30 min — usually means every backend for that capability is at
  capacity or unhealthy.
- Cloud GPUs (Aliyun/Tencent) mount as `http_endpoint` backends via the
  adapter (`deploy/57-adapter.yaml`); the control-plane prober (30s) removes
  a failing endpoint from the pool and re-admits it on recovery.
