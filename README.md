# AI Atomic Capability Platform

A platform for hosting and operating AI capabilities. Provides capability
registry, gateway access (API key auth / rate limiting / routing),
multi-dimensional metering and quotas, version management with release
gates (eval / load-test evidence), usage reporting, auditing, and a
developer portal (capability catalog / playground / key management /
usage dashboards).

## Architecture

```mermaid
flowchart TB
    subgraph Gateway["Gateway (APISIX)"]
        GW["key-auth · RPM/concurrency limits · routing · upstream timeouts · Prometheus metrics"]
    end
    subgraph ControlPlane["Control Plane (FastAPI)"]
        CTRL["registry · backend pool (local cards + cloud GPUs) · version gates · subscriptions/quotas · metering · audit · async task engine"]
    end
    subgraph Portal["Portal (Next.js)"]
        PORT["catalog · playground · usage · admin"]
    end
    subgraph Runtimes["Compute Plane"]
        CAP1["platform capabilities (BentoML)"]
        CAP2["bare APIs via generic adapter"]
        CAP3["external GPU endpoints (cloud instances)"]
    end
    GW --> CAP1 & CAP2
    PORT --> CTRL
    CTRL -->|task queue, per-backend concurrency gate, health probe| CAP1 & CAP2 & CAP3
    CAP1 & CAP2 -->|usage reporting| CTRL
    CTRL --> PG[(PostgreSQL)] & RD[(Redis)]
```

The control plane and the compute plane are decoupled: a capability's
execution points are rows in a backend registry (`capability_backends`) —
a local GPU pod, a rented Aliyun/Tencent cloud GPU endpoint, or an
algorithm team's bare FastAPI behind the generic adapter. Local cards and
cloud GPUs share one routing pool (weight + health probe + per-backend
concurrency caps); mounting a new compute node is a registry row, not a
code change.

## Repository Layout

| Path | Contents |
|---|---|
| `services/control-plane` | Control plane: registry / backend pool / gates / quotas / metering / audit / async task engine (FastAPI + SQLAlchemy) |
| `services/adapter` | Generic adapter: zero-code onboarding for bare algorithm APIs and cloud GPU HTTP endpoints |
| `services/portal` | Developer portal (Next.js 15 + Tailwind) |
| `capabilities/` | Capability implementations (algorithm kernel + factory shell); see README in each package |
| `template-poc-serving` | Capability factory template (engineering shell: concurrency / batching / backpressure / usage reporting / record-replay) |
| `deploy/` | Kubernetes deployment manifests (kustomize + helm values + DCGM exporter + Grafana dashboards) |
| `tools/` | Platform CLI (`cap.py`: capability init / handoff checklist / register) and load-test tooling |
| `docs/` | [Onboarding guide](docs/onboarding.md) · [Deployment runbook](docs/deployment.md) · [Async task protocol](docs/task-protocol.md) |

## Getting Started

- Deployment flow: [docs/deployment.md](docs/deployment.md)
- Capability onboarding (POC → production): [docs/onboarding.md](docs/onboarding.md)
- Business integration for long tasks (Base URL + API key swap): [docs/task-protocol.md](docs/task-protocol.md)
- Interaction modes: sync / streaming (SSE) / async-job, declared at registration

## Tech Stack

APISIX · FastAPI · SQLAlchemy + PostgreSQL · Redis · Next.js 15 · BentoML ·
kube-prometheus-stack + Loki

## License

[MIT](LICENSE)
