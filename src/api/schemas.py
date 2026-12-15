from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str = Field(min_length=1, max_length=100_000)


class ChatRequest(BaseModel):
    conversation_id: str | None = None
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
