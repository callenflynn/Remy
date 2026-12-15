from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid4())


class ImmutableAuditError(RuntimeError):
    """Raised when code tries to change an append-only audit record."""


class Base(DeclarativeBase):
    pass


class Person(Base):
    """A human identity. trust_rank is the stored authorization level."""

    __tablename__ = "people"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    subject_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    trust_rank: Mapped[int] = mapped_column(Integer, default=2)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class PersonExternalIdentity(Base):
    """An explicitly linked external account, such as a Discord user ID."""

    __tablename__ = "person_external_identities"
    __table_args__ = (
        UniqueConstraint("connector", "external_id", name="uq_person_external_identity"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), index=True)
    connector: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(128))
    linked_by_person_id: Mapped[str | None] = mapped_column(
        ForeignKey("people.id"), nullable=True
    )
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AgentProfile(Base):
    """A Hermes agent instance owned by a person. Never a human identity."""

    __tablename__ = "agent_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    lifecycle_state: Mapped[str] = mapped_column(String(32), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class AuditEvent(Base):
    """Append-only security and authorization event."""

    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor_id: Mapped[str] = mapped_column(String(128), index=True)
    action: Mapped[str] = mapped_column(String(128))
    decision: Mapped[str] = mapped_column(String(32))
    resource: Mapped[str] = mapped_column(String(256))
    reason: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, index=True
    )


class Approval(Base):
    """A persisted, exact-parameter approval request for a gated action."""

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    requested_by_person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), index=True)
    action: Mapped[str] = mapped_column(String(128))
    resource: Mapped[str] = mapped_column(String(256))
    parameters_json: Mapped[str] = mapped_column(Text, default="{}")
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by_person_id: Mapped[str | None] = mapped_column(
        ForeignKey("people.id"), nullable=True
    )
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TrustGrant(Base):
    """An explicit, scoped, revocable rank-1 capability grant."""

    __tablename__ = "trust_grants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), index=True)
    granted_by_person_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    capability: Mapped[str] = mapped_column(String(64))
    resource_scope: Mapped[str] = mapped_column(String(256))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_person_id: Mapped[str | None] = mapped_column(
        ForeignKey("people.id"), nullable=True
    )
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_audit_event_id: Mapped[str | None] = mapped_column(
        ForeignKey("audit_events.id"), nullable=True
    )
    revoked_audit_event_id: Mapped[str | None] = mapped_column(
        ForeignKey("audit_events.id"), nullable=True
    )


class ConversationShare(Base):
    """An explicit, revocable share of a conversation to another person."""

    __tablename__ = "conversation_shares"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    shared_with_person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), index=True)
    access_level: Mapped[str] = mapped_column(String(16), default="read")
    created_by_person_id: Mapped[str] = mapped_column(ForeignKey("people.id"))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_person_id: Mapped[str | None] = mapped_column(
        ForeignKey("people.id"), nullable=True
    )
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_audit_event_id: Mapped[str | None] = mapped_column(
        ForeignKey("audit_events.id"), nullable=True
    )
    revoked_audit_event_id: Mapped[str | None] = mapped_column(
        ForeignKey("audit_events.id"), nullable=True
    )


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="New conversation")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    actor_person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), index=True)
    role: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text)
    provenance: Mapped[str] = mapped_column(String(32), default="stated")
    source: Mapped[str] = mapped_column(String(64), default="chat")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    memory_type: Mapped[str] = mapped_column(String(32), default="note")
    importance: Mapped[int] = mapped_column(Integer, default=1)
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    review_state: Mapped[str] = mapped_column(String(16), default="committed")
    retention_review_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


@event.listens_for(AuditEvent, "before_update")
def _block_audit_update(mapper: object, connection: object, target: AuditEvent) -> None:
    raise ImmutableAuditError("Audit events are append-only and cannot be updated.")


@event.listens_for(AuditEvent, "before_delete")
def _block_audit_delete(mapper: object, connection: object, target: AuditEvent) -> None:
    raise ImmutableAuditError("Audit events are append-only and cannot be deleted.")
