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
        GW["key-auth · RPM/concurrency limits · routing · Prometheus metrics"]
    end
    subgraph ControlPlane["Control Plane (FastAPI)"]
        CTRL["registry · version gates · subscriptions/quotas · metering · audit · async jobs"]
    end
    subgraph Portal["Portal (Next.js)"]
        PORT["catalog · playground · usage · admin"]
    end
    subgraph Runtimes["Capability Runtimes (BentoML)"]
        CAP1["sync capabilities (OCR/CV)"]
        CAP2["streaming capabilities (SSE)"]
        CAP3["async job capabilities"]
    end
    GW --> CAP1 & CAP2 & CAP3
    PORT --> CTRL
    CAP1 & CAP2 & CAP3 -->|usage reporting| CTRL
    CTRL --> PG[(PostgreSQL)] & RD[(Redis)]
```

## Repository Layout

| Path | Contents |
|---|---|
| `services/control-plane` | Control plane: registry / gates / quotas / metering / audit / async jobs (FastAPI + SQLAlchemy) |
| `services/portal` | Developer portal (Next.js 15 + Tailwind) |
| `capabilities/` | Capability implementations (algorithm kernel + factory shell); see README in each package |
| `template-poc-serving` | Capability factory template (engineering shell: concurrency / batching / backpressure / usage reporting / record-replay) |
| `deploy/` | Kubernetes deployment manifests (kustomize + helm values) |
| `tools/` | Platform CLI (`cap.py`: capability init / handoff checklist / register) and load-test tooling |
| `docs/` | [Onboarding guide](docs/onboarding.md) · [Deployment runbook](docs/deployment.md) |

## Getting Started

- Deployment flow: [docs/deployment.md](docs/deployment.md)
- Capability onboarding (POC → production): [docs/onboarding.md](docs/onboarding.md)
- Interaction modes: sync / streaming (SSE) / async-job, declared at registration

## Tech Stack

APISIX · FastAPI · SQLAlchemy + PostgreSQL · Redis · Next.js 15 · BentoML ·
kube-prometheus-stack + Loki

## License

[MIT](LICENSE)
