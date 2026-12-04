"""Authenticated Study AI chatbot routes grounded in Milestone 4 knowledge."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.core.config import Settings, get_settings
from app.database.connection import get_db_session
from app.schemas.auth import AuthenticatedUser
from app.schemas.intelligence import ChatRequest, ChatResponse
from app.services.chatbot_service import StudyChatService

router = APIRouter(prefix="/api/v1/chat", tags=["Study AI Chatbot"])


def get_study_chat_service(
    settings: Settings = Depends(get_settings),
) -> StudyChatService:
    """Dependency factory allowing clean Gemini mocking in automated tests."""
    return StudyChatService(settings)


@router.post(
    "/ask",
    response_model=ChatResponse,
    summary="Ask HelpJuniors Study AI a question grounded in authorized academic intelligence",
)
async def ask_study_chatbot(
    body: ChatRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    chat_service: StudyChatService = Depends(get_study_chat_service),
) -> ChatResponse:
    return await chat_service.answer_question(
        session,
        current_user=current_user,
        request=body,
    )
