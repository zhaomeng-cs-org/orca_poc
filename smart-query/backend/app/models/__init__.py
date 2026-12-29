"""Import every model module so ``Base.metadata`` is always complete."""

from app.models.base import Base
from app.models.outbox import OutboxEvent
from app.models.query import (
    AuditQueryLog,
    ExportTask,
    QueryFeedback,
    QuerySession,
    QuerySql,
    QueryTurn,
    QuotaPolicy,
    QuotaUsage,
)
from app.models.rbac import Permission, Role, RolePermission, Tenant, User, UserRole
from app.models.semantic import (
    AgentConfig,
    Datasource,
    EvalCase,
    EvalSet,
    Metric,
    MetricLineage,
    PromptTemplate,
    Release,
    SemanticColumn,
    SemanticModel,
    SemanticTable,
    Synonym,
)

__all__ = [
    "AgentConfig",
    "AuditQueryLog",
    "Base",
    "Datasource",
    "EvalCase",
    "EvalSet",
    "ExportTask",
    "Metric",
    "MetricLineage",
    "OutboxEvent",
    "Permission",
    "PromptTemplate",
    "QueryFeedback",
    "QuerySession",
    "QuerySql",
    "QueryTurn",
    "QuotaPolicy",
    "QuotaUsage",
    "Release",
    "Role",
    "RolePermission",
    "SemanticColumn",
    "SemanticModel",
    "SemanticTable",
    "Synonym",
    "Tenant",
    "User",
    "UserRole",
]
