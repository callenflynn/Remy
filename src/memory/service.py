from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.models import Conversation, Message


class MemoryService:
    """Persistence boundary; retrieval, pruning, and vector search come later."""

    async def create_conversation(self, session: AsyncSession, owner_id: str) -> Conversation:
        conversation = Conversation(owner_id=owner_id)
        session.add(conversation)
        await session.commit()
        await session.refresh(conversation)
        return conversation

    async def append_message(
        self,
        session: AsyncSession,
        conversation_id: str,
        role: str,
        content: str,
    ) -> Message:
        message = Message(
            conversation_id=conversation_id,
            role=role,
            content=content,
        )
        session.add(message)
        await session.commit()
        await session.refresh(message)
        return message

    async def list_messages(self, session: AsyncSession, conversation_id: str) -> list[Message]:
        result = await session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
        )
        return list(result.scalars())
