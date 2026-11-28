"""All ORM models — importing this module registers every mapper."""

from app.models.apikey import ApiKey, ApiKeyStatus
from app.models.audit import AuditLog
from app.models.backend import BackendKind, BackendZone, CapabilityBackend
from app.models.base import Base
from app.models.capability import (
    Capability,
    CapabilityCategory,
    CapabilityStatus,
    CapabilityVersion,
    EvalRun,
    VersionStatus,
)
from app.models.job import AsyncJob
from app.models.subscription import SlaTier, Subscription, SubscriptionStatus
from app.models.tenant import Tenant, TenantKind, TenantStatus, Workspace
from app.models.usage import UsageDailyRollup, UsageEvent

__all__ = [
    "ApiKey",
    "ApiKeyStatus",
    "AsyncJob",
    "AuditLog",
    "BackendKind",
    "BackendZone",
    "Base",
    "Capability",
    "CapabilityBackend",
    "CapabilityCategory",
    "CapabilityStatus",
    "CapabilityVersion",
    "EvalRun",
    "SlaTier",
    "Subscription",
    "SubscriptionStatus",
    "Tenant",
    "TenantKind",
    "TenantStatus",
    "UsageDailyRollup",
    "UsageEvent",
    "VersionStatus",
    "Workspace",
]
