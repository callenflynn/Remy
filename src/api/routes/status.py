from fastapi import APIRouter, Depends

from src.api.config import Settings, get_settings
from src.api.schemas import MeOut, PersonStatusOut, ProviderStateOut, ProviderStatusOut
from src.api.security import Principal, TrustRank, authenticated_principal
from src.connectors.status import connector_status
from src.gateway.image_provider import image_provider_status
from src.gateway.openai_compatible import chat_provider_status

router = APIRouter(prefix="/v1", tags=["status"])


def _providers(settings: Settings) -> ProviderStatusOut:
    return ProviderStatusOut(
        chat=ProviderStateOut(**chat_provider_status(settings)),
        images=ProviderStateOut(**image_provider_status(settings)),
        connectors={
            name: ProviderStateOut(**state)
            for name, state in connector_status(settings).items()
        },
    )


def build_me(principal: Principal, settings: Settings) -> MeOut:
    return MeOut(
        person=PersonStatusOut(
            id=principal.person_id,
            subject_id=principal.subject_id,
            trust_rank=int(principal.rank),
            is_owner=principal.rank is TrustRank.OWNER,
            capabilities=sorted(capability.value for capability in principal.capabilities),
            is_delegated=principal.is_delegated,
        ),
        providers=_providers(settings),
    )


@router.get("/me", response_model=MeOut)
async def me(
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> MeOut:
    return build_me(principal, settings)


@router.get("/providers/status", response_model=ProviderStatusOut)
async def providers_status(
    principal: Principal = Depends(authenticated_principal),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ProviderStatusOut:
    return _providers(settings)
