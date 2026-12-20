"""Response and request bodies of the triage routes."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

TriageStatus = Literal["open", "investigating", "resolved", "not_an_issue"]
TriageRole = Literal["viewer", "analyst"]
WorkspaceKind = Literal["main", "demo"]
AuditAction = Literal["created", "acknowledged", "status_changed", "note_added"]
ErrorCode = Literal[
    "not_found", "no_workspace", "forbidden", "stale", "limit_reached", "demo_full",
    "already_member", "invalid", "busy",
]


class WorkspaceOut(BaseModel):
    workspace_id: UUID
    kind: WorkspaceKind
    role: TriageRole
    expires_at: datetime | None = Field(description="Null for the main workspace.")


class MeOut(BaseModel):
    user_id: str
    workspaces: list[WorkspaceOut] = Field(
        description="Live workspaces the user belongs to (at most one today); empty for a "
        "signed-in user who has not started a demo and was not added to the main workspace."
    )


class TriagedExceptionOut(BaseModel):
    """A flag of marts.exception_list with this workspace's triage state.
    A flag nobody has touched is open, with version 0."""

    date: date
    store_id: int
    store_name: str | None
    rule_id: str
    actual_value: float
    expected_low: float
    expected_high: float
    distance_from_band: float
    severity_score: float
    severity_level: str
    status: TriageStatus
    acknowledged_by: str | None
    acknowledged_at: datetime | None
    updated_by: str | None
    updated_at: datetime | None
    version: int = Field(description="0 until the first change; send it back with a status change.")
    note_count: int


class TriagedExceptionsOut(BaseModel):
    workspace: WorkspaceOut
    total: int
    limit: int
    offset: int
    items: list[TriagedExceptionOut]


class NoteOut(BaseModel):
    note_id: int
    author_id: str
    body: str
    created_at: datetime


class AuditEntryOut(BaseModel):
    audit_id: int
    occurred_at: datetime
    actor_id: str
    action: AuditAction
    old_value: dict[str, Any] | None
    new_value: dict[str, Any] | None


class TriagedExceptionDetailOut(BaseModel):
    workspace: WorkspaceOut
    exception: TriagedExceptionOut
    notes: list[NoteOut]
    audit: list[AuditEntryOut]


class TriagedExceptionChangeOut(BaseModel):
    exception: TriagedExceptionOut


class NoteCreatedOut(BaseModel):
    note: NoteOut
    exception: TriagedExceptionOut


class OrphanOut(BaseModel):
    flag_date: date
    store_id: int
    rule_id: str
    status: TriageStatus
    updated_at: datetime


class OrphansOut(BaseModel):
    workspace: WorkspaceOut
    items: list[OrphanOut]


class DemoOut(BaseModel):
    workspace: WorkspaceOut


class DemoCapacityOut(BaseModel):
    available: bool = Field(description="Whether a new demo can start now.")
    seats_left: int = Field(ge=0, le=50, description="How many more demos can start (of 50).")


class StatusChangeIn(BaseModel):
    status: TriageStatus
    version: int = Field(ge=0, description="The version last read; 0 for a flag never changed.")


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=1000)


class TriageErrorOut(BaseModel):
    detail: str
    code: ErrorCode
    current: TriagedExceptionOut | None = Field(
        default=None, description="The state now, on a stale status change."
    )
