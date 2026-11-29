"""Compute backend node — the control/compute-plane decoupling seam.

One row is one schedulable execution point: a local GPU pod (k8s_service,
one row per pinned card) or an external HTTP endpoint such as a rented
cloud GPU instance (http_endpoint). Local cards and cloud GPUs are treated
identically by routing/scheduling: weight + health + max_concurrency.
"""

import enum
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class BackendKind(str, enum.Enum):
    k8s_service = "k8s_service"  # in-cluster Service (address = Service name)
    http_endpoint = "http_endpoint"  # external HTTP endpoint (address = full URL)


class BackendZone(str, enum.Enum):
    local = "local"  # on-prem GPU cards
    cloud = "cloud"  # rented cloud GPU instances / external endpoints


class CapabilityBackend(TimestampMixin, Base):
    __tablename__ = "capability_backends"
    __table_args__ = (UniqueConstraint("capability_id", "name", name="uq_backend_cap_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    capability_id: Mapped[int] = mapped_column(
        ForeignKey("capabilities.id"), nullable=False, index=True
    )
    # Ops-facing instance name, e.g. "local-gpu-0", "aliyun-gn6i-1"
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[BackendKind] = mapped_column(
        Enum(BackendKind, name="backend_kind"), nullable=False
    )
    zone: Mapped[BackendZone] = mapped_column(
        Enum(BackendZone, name="backend_zone"), default=BackendZone.local, nullable=False
    )
    # k8s_service: Service name (DNS-1123); http_endpoint: http(s)://host[:port]
    address: Mapped[str] = mapped_column(String(300), nullable=False)
    # Service port for k8s_service; 0 (unused) for http_endpoint
    port: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Request path of the inference endpoint, e.g. "/predict". Appended to the
    # Service address for k8s_service; for http_endpoint only when the address
    # itself carries no path.
    call_path: Mapped[str] = mapped_column(String(200), default="/predict", nullable=False)
    # Max concurrent in-flight tasks on this backend; a GPU card is typically 1
    max_concurrency: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # Routing pool weight (higher = preferred); enabled=False removes from pool
    weight: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Health state. k8s_service health is kubelet's job (defaults healthy);
    # http_endpoint is probed by the control-plane prober.
    healthy: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
