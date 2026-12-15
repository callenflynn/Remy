import json

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.api import administration
from src.api.db import get_session
from src.api.models import AgentProfile
from src.api.schemas import (
    ExternalIdentityCreate,
    ExternalIdentityOut,
    GrantCreate,
    GrantOut,
    GrantRevoke,
    PersonCreate,
    PersonOut,
    PersonRevoke,
    ProfileCreate,
    ProfileOut,
    ProfileUpdate,
    RankChange,
)
from src.api.security import Principal, authenticated_principal

router = APIRouter(prefix="/v1", tags=["administration"])


def profile_payload(profile: AgentProfile) -> ProfileOut:
    try:
        settings = json.loads(profile.settings_json or "{}")
    except json.JSONDecodeError:
        settings = {}
    return ProfileOut(
        id=profile.id,
        owner_person_id=profile.owner_person_id,
        name=profile.name,
        settings=settings,
        lifecycle_state=profile.lifecycle_state,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


@router.get("/people", response_model=list[PersonOut])
async def list_people(
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[PersonOut]:
    people = await administration.list_people(session, principal)
    return [PersonOut.model_validate(person) for person in people]


@router.post("/people", response_model=PersonOut, status_code=201)
async def create_person(
    payload: PersonCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PersonOut:
    person = await administration.create_person(
        session,
        principal,
        subject_id=payload.subject_id,
        trust_rank=payload.trust_rank,
    )
    return PersonOut.model_validate(person)


@router.post("/profiles", response_model=ProfileOut, status_code=201)
async def create_profile(
    payload: ProfileCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ProfileOut:
    profile = await administration.create_profile(
        session,
        principal,
        name=payload.name,
        owner_person_id=payload.owner_person_id,
        settings=payload.settings,
    )
    return profile_payload(profile)


@router.patch("/profiles/{profile_id}", response_model=ProfileOut)
async def update_profile(
    profile_id: str,
    payload: ProfileUpdate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ProfileOut:
    profile = await administration.update_profile(
        session,
        principal,
        profile_id=profile_id,
        name=payload.name,
        settings=payload.settings,
        lifecycle_state=payload.lifecycle_state,
    )
    return profile_payload(profile)


@router.get("/profiles", response_model=list[ProfileOut])
async def list_profiles(
    owner_person_id: str | None = None,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[ProfileOut]:
    profiles = await administration.list_profiles(
        session, principal, owner_person_id=owner_person_id
    )
    return [profile_payload(profile) for profile in profiles]


@router.post("/grants", response_model=GrantOut, status_code=201)
async def create_grant(
    payload: GrantCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> GrantOut:
    grant = await administration.create_grant(
        session,
        principal,
        person_id=payload.person_id,
        capability=payload.capability,
        resource_scope=payload.resource_scope,
        reason=payload.reason,
    )
    return GrantOut.model_validate(grant)


@router.post("/grants/{grant_id}/revoke", response_model=GrantOut)
async def revoke_grant(
    grant_id: str,
    payload: GrantRevoke,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> GrantOut:
    grant = await administration.revoke_grant(
        session,
        principal,
        grant_id=grant_id,
        reason=payload.reason,
    )
    return GrantOut.model_validate(grant)


@router.post("/people/{person_id}/rank", response_model=PersonOut)
async def change_rank(
    person_id: str,
    payload: RankChange,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PersonOut:
    person = await administration.change_rank(
        session,
        principal,
        person_id=person_id,
        rank=payload.rank,
        reason=payload.reason,
    )
    return PersonOut.model_validate(person)


@router.post("/people/{person_id}/revoke", response_model=PersonOut)
async def revoke_person(
    person_id: str,
    payload: PersonRevoke,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PersonOut:
    person = await administration.revoke_person(
        session,
        principal,
        person_id=person_id,
        reason=payload.reason,
    )
    return PersonOut.model_validate(person)


@router.post(
    "/people/{person_id}/external-identities",
    response_model=ExternalIdentityOut,
    status_code=201,
)
async def link_external_identity(
    person_id: str,
    payload: ExternalIdentityCreate,
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> ExternalIdentityOut:
    link = await administration.link_external_identity(
        session,
        principal,
        person_id=person_id,
        connector=payload.connector,
        external_id=payload.external_id,
    )
    return ExternalIdentityOut.model_validate(link)
