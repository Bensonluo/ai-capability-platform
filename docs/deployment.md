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
