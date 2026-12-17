from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str = Field(min_length=1, max_length=100_000)


class ChatRequest(BaseModel):
    conversation_id: str | None = None
    request_id: str | None = Field(
        default=None, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$"
    )
    messages: list[ChatMessage] = Field(min_length=1, max_length=100)


class ConversationCreate(BaseModel):
    title: str = Field(default="New conversation", min_length=1, max_length=200)


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_person_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)


class MemoryMessageCreate(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str = Field(min_length=1, max_length=100_000)
    provenance: Literal["stated", "inferred", "disputed", "imported"] = "stated"
    source: str = Field(default="chat", min_length=1, max_length=64)


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    actor_person_id: str
    role: str
    content: str
    provenance: str
    source: str
    observed_at: datetime
    created_at: datetime
    edited_at: datetime | None = None
    archived_at: datetime | None = None
    memory_type: str = "note"
    importance: int = 1
    confidence: float = 1.0
    review_state: str = "committed"
    retention_review_at: datetime | None = None


class MemoryMessageUpdate(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=100_000)
    provenance: Literal["stated", "inferred", "disputed", "imported"] | None = None
    source: str | None = Field(default=None, min_length=1, max_length=64)
    memory_type: Literal["fact", "preference", "event", "note", "summary"] | None = None
    importance: int | None = Field(default=None, ge=0, le=3)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    retention_review_at: datetime | None = None
    clear_retention_review: bool = False


class SummaryOut(BaseModel):
    conversation_id: str
    message_count: int
    summary: str


class ExportOut(BaseModel):
    conversation: ConversationOut
    messages: list[MessageOut]


class ProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    owner_person_id: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class ProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    settings: dict[str, Any] | None = None
    lifecycle_state: Literal["active", "disabled", "archived"] | None = None


class ProfileOut(BaseModel):
    id: str
    owner_person_id: str
    name: str
    settings: dict[str, Any]
    lifecycle_state: str
    created_at: datetime
    updated_at: datetime


class GrantCreate(BaseModel):
    person_id: str = Field(min_length=1)
    capability: str = Field(min_length=1, max_length=64)
    resource_scope: str = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=1)


class GrantRevoke(BaseModel):
    reason: str = Field(min_length=1)


class GrantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    person_id: str
    granted_by_person_id: str
    capability: str
    resource_scope: str
    reason: str
    created_at: datetime
    revoked_at: datetime | None
    revoked_by_person_id: str | None
    revocation_reason: str | None
    created_audit_event_id: str | None
    revoked_audit_event_id: str | None


class PersonCreate(BaseModel):
    subject_id: str = Field(min_length=1, max_length=128)
    trust_rank: Literal[1, 2] = 2


class RankChange(BaseModel):
    rank: Literal[1, 2]
    reason: str = Field(min_length=1)


class PersonRevoke(BaseModel):
    reason: str = Field(min_length=1)


class PersonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    subject_id: str
    trust_rank: int
    is_active: bool
    revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ExternalIdentityCreate(BaseModel):
    connector: str = Field(min_length=1, max_length=32)
    external_id: str = Field(min_length=1, max_length=128)


class ExternalIdentityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    person_id: str
    connector: str
    external_id: str
    linked_by_person_id: str | None
    linked_at: datetime


class ConversationShareCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_level: Literal["read", "write"] = "read"
    reason: str = Field(min_length=1, max_length=500)
    recipient_person_id: str | None = Field(default=None, max_length=36)
    expires_in_seconds: int | None = Field(default=None, ge=60, le=31_536_000)


class ConversationShareRevoke(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)


class ConversationShareOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    shared_with_person_id: str
    scope: str = "conversation"
    access_level: str
    created_by_person_id: str
    reason: str
    created_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None
    revoked_by_person_id: str | None
    revocation_reason: str | None


class MemoryRecordPropose(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(min_length=1, max_length=36)
    content: str = Field(min_length=1, max_length=20_000)
    structured_value: dict[str, Any] | None = None
    memory_type: Literal["fact", "preference", "event", "note", "summary"] = "note"
    importance: int = Field(default=1, ge=0, le=3)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    provenance: Literal["stated", "inferred", "imported"] = "stated"
    claim_status: Literal["stated", "inferred", "disputed"] | None = None
    source_message_id: str | None = Field(default=None, max_length=36)
    source_reference: str | None = Field(default=None, max_length=256)
    observed_at: datetime | None = None
    reason: str | None = Field(default=None, max_length=500)


class MemoryRecordUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str | None = Field(default=None, min_length=1, max_length=20_000)
    structured_value: dict[str, Any] | None = None
    memory_type: Literal["fact", "preference", "event", "note", "summary"] | None = None
    importance: int | None = Field(default=None, ge=0, le=3)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    provenance: Literal["stated", "inferred", "imported"] | None = None
    claim_status: Literal["stated", "inferred", "disputed"] | None = None
    correction_reference: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=500)


class MemoryRecordDispute(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=1000)


class MemoryRecordOut(BaseModel):
    id: str
    owner_person_id: str
    conversation_id: str
    source_message_id: str | None = None
    source_reference: str | None = None
    created_by_person_id: str
    updated_by_person_id: str
    content: str
    structured_value: dict[str, Any] | None = None
    memory_type: str
    importance: int
    confidence: float
    provenance: str
    claim_status: str
    review_state: str
    state: str
    observed_at: datetime
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None
    deleted_at: datetime | None = None
    corrected_at: datetime | None = None
    correction_reference: str | None = None
    reviewed_at: datetime | None = None
    dispute_reason: str | None = None


class MemoryRecordExportOut(BaseModel):
    conversation_id: str
    record_count: int
    records: list[MemoryRecordOut]


class PruneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(min_length=1, max_length=36)
    owner_person_id: str | None = Field(default=None, max_length=36)
    older_than_days: int = Field(default=30, ge=1, le=3650)
    max_importance: int = Field(default=1, ge=0, le=3)
    max_records: int = Field(default=100, ge=1, le=200)
    time_limit_ms: int = Field(default=2000, ge=50, le=10_000)
    operation: Literal["suggest", "archive", "delete"] = "suggest"
    dry_run: bool = True
    reason: str = Field(min_length=1, max_length=500)


class PruneCandidateOut(BaseModel):
    id: str
    conversation_id: str
    owner_person_id: str
    memory_type: str
    importance: int
    confidence: float
    claim_status: str
    observed_at: datetime
    created_at: datetime
    state: str


class PruneOut(BaseModel):
    operation: str
    dry_run: bool
    conversation_id: str
    max_records: int
    time_limit_ms: int
    candidate_count: int
    processed_count: int
    stop_condition: str
    audit_event_id: str | None = None
    candidates: list[PruneCandidateOut] = Field(default_factory=list)


class ApprovalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1, max_length=128)
    resource: str = Field(min_length=1, max_length=256)
    parameters: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(min_length=1, max_length=500)
    request_id: str | None = Field(default=None, max_length=64)
    conversation_id: str | None = Field(default=None, max_length=36)


class ApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class ApprovalOut(BaseModel):
    id: str
    requested_by_person_id: str
    action: str
    resource: str
    parameters: dict[str, Any]
    reason: str
    status: str
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    decided_by_person_id: str | None
    decision_reason: str | None
    consumed_at: datetime | None
    expired_at: datetime | None = None
    request_id: str | None = None
    conversation_id: str | None = None
    created_audit_event_id: str | None = None
    decided_audit_event_id: str | None = None
    consumed_audit_event_id: str | None = None
    side_effects: str = ""


class ActionAuthorize(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["terminal", "external_message"] | None = None
    action: Literal[
        "terminal.execute",
        "external_message.send",
        "file.write",
        "file.delete",
        "public.publish",
    ] | None = None
    target: str | None = Field(default=None, min_length=1, max_length=256)
    channel: str | None = Field(default=None, min_length=1, max_length=64)
    recipient: str | None = Field(default=None, min_length=1, max_length=256)
    command_hash: str | None = Field(default=None, min_length=1, max_length=128)
    content_hash: str | None = Field(default=None, min_length=1, max_length=128)
    path: str | None = Field(default=None, min_length=1, max_length=256)


class ActionAuthorizedOut(BaseModel):
    authorized: bool
    action: str
    resource: str


class ActionSpecOut(BaseModel):
    action: str
    capability: str
    required_parameters: list[str]
    approval_required: bool
    side_effects: str


class ArtifactCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(min_length=1, max_length=36)
    artifact_type: Literal["chart", "table", "image", "code", "file", "text", "markdown"]
    title: str = Field(min_length=1, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)
    source_message_id: str | None = Field(default=None, max_length=36)
    provenance: str = Field(default="chat", min_length=1, max_length=64)
    alt_text: str | None = Field(default=None, max_length=500)
    request_id: str | None = Field(
        default=None, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$"
    )


class ArtifactOut(BaseModel):
    id: str
    owner_person_id: str
    conversation_id: str
    source_message_id: str | None = None
    artifact_type: str
    title: str
    payload: dict[str, Any]
    provenance: str
    status: str
    error_code: str | None = None
    error_message: str | None = None
    provider: str | None = None
    model: str | None = None
    alt_text: str | None = None
    content_url: str | None = None
    created_at: datetime
    updated_at: datetime


class ArtifactExportOut(ArtifactOut):
    exported_at: datetime


class ProviderStateOut(BaseModel):
    configured: bool
    provider: str | None = None
    model: str | None = None


class ProviderStatusOut(BaseModel):
    chat: ProviderStateOut
    images: ProviderStateOut
    connectors: dict[str, ProviderStateOut] = Field(default_factory=dict)


class PersonStatusOut(BaseModel):
    id: str
    subject_id: str
    trust_rank: int
    is_owner: bool
    capabilities: list[str]
    is_delegated: bool


class MeOut(BaseModel):
    person: PersonStatusOut
    providers: ProviderStatusOut


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class CredentialSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class CredentialOut(BaseModel):
    person_id: str
    username: str
    updated_at: datetime


class SetupStatusOut(BaseModel):
    setup_required: bool
    agent_name: str
    provider_configured: bool


class SetupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_name: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=12, max_length=256)
    provider_api_key: str = Field(default="", max_length=4096)
    provider_model: str = Field(default="", max_length=256)
    provider_base_url: str = Field(default="", max_length=2048)


class SetupModelsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_api_key: str = Field(default="", max_length=4096)
    provider_base_url: str = Field(default="", max_length=2048)


class SetupModelsOut(BaseModel):
    models: list[str]


class CronJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    prompt: str = Field(min_length=1, max_length=20_000)
    schedule: str = Field(min_length=1, max_length=128)


class CronJobUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    prompt: str | None = Field(default=None, min_length=1, max_length=20_000)
    schedule: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None


class CronJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_person_id: str
    name: str
    prompt: str
    schedule: str
    enabled: bool
    next_run_at: datetime
    last_run_at: datetime | None
    last_status: str | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class CronRunResultOut(BaseModel):
    job_id: str
    status: str
    output: str | None = None
    next_run_at: datetime | None = None
