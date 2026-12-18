from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import auth as auth_service
from src.api.audit import add_audit_event, record_audit
from src.api.config import Settings, get_settings
from src.api.db import get_session
from src.api.errors import InvalidRequest, ResourceNotFound
from src.api.models import Person
from src.api.policy import authorize_identity_management
from src.api.routes.status import build_me
from src.api.schemas import CredentialOut, CredentialSet, LoginRequest, MeOut
from src.api.security import (
    IdentityUnavailable,
    Principal,
    authenticated_principal,
    principal_for_person,
)

router = APIRouter(prefix="/v1", tags=["auth"])


@router.post("/auth/login", response_model=MeOut)
async def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> MeOut:
    person = await auth_service.authenticate(
        session, payload.username, payload.password, request=request, settings=settings
    )
    if person is None:
        await record_audit(
            session,
            actor_id="anonymous",
            action="authenticate",
            decision="denied",
            resource="session",
            reason="Invalid username or password.",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )
    try:
        token, _session_record = await auth_service.create_session(session, person, settings)
        await add_audit_event(
            session,
            actor_id=person.id,
            action="auth.login",
            decision="allowed",
            resource="session",
            reason="Password login succeeded.",
            metadata={"subject_id": person.subject_id, "auth_source": "password"},
        )
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Session storage is unavailable; login failed.") from exc
    except Exception:
        await session.rollback()
        raise
    principal: Principal = await principal_for_person(session, person, auth_source="session")
    response.set_cookie(
        key=settings.remy_session_cookie_name,
        value=token,
        max_age=settings.remy_session_ttl_seconds,
        httponly=True,
        secure=settings.remy_cookie_secure,
        samesite="lax",
        path="/",
    )
    return build_me(principal, settings)


@router.post("/auth/logout", status_code=204)
async def logout(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> Response:
    token = request.cookies.get(settings.remy_session_cookie_name)
    response = Response(status_code=204)
    response.delete_cookie(
        key=settings.remy_session_cookie_name,
        path="/",
        secure=settings.remy_cookie_secure,
        httponly=True,
        samesite="lax",
    )
    if not token:
        return response
    person = await auth_service.revoke_session_token(session, token)
    if person is not None:
        try:
            await add_audit_event(
                session,
                actor_id=person.id,
                action="auth.logout",
                decision="allowed",
                resource="session",
                reason="Session logout succeeded.",
            )
            await session.commit()
        except SQLAlchemyError as exc:
            await session.rollback()
            raise IdentityUnavailable("Session storage is unavailable; logout failed.") from exc
    return response


@router.put("/people/{person_id}/credentials", response_model=CredentialOut)
async def set_person_credentials(
    person_id: str,
    payload: CredentialSet,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> CredentialOut:
    await authorize_identity_management(
        session,
        principal,
        action="identity.credential.authorize",
        resource=f"person:{person_id}",
    )
    try:
        result = await session.execute(select(Person).where(Person.id == person_id))
        person = result.scalar_one_or_none()
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Identity storage is unavailable.") from exc
    if person is None:
        raise ResourceNotFound("Person not found.")
    if not person.is_active or person.revoked_at is not None:
        raise InvalidRequest("The target person is not active.")
    credential = await auth_service.set_credential(
        session,
        person,
        username=payload.username,
        password=payload.password,
    )
    try:
        await add_audit_event(
            session,
            actor_id=principal.person_id,
            action="identity.credential.set",
            decision="allowed",
            resource=f"person:{person.id}",
            reason="Owner provisioned a person login credential.",
            metadata={"person_id": person.id, "username": credential.username},
        )
        await session.commit()
        await session.refresh(credential)
    except SQLAlchemyError as exc:
        await session.rollback()
        raise IdentityUnavailable("Credential storage is unavailable.") from exc
    except Exception:
        await session.rollback()
        raise
    return CredentialOut(
        person_id=credential.person_id,
        username=credential.username,
        updated_at=credential.updated_at,
    )
