"""Narrow registry of approval-gated actions.

The browser supplies one of these explicit known action types. It can never
supply a capability name directly. Each action maps to one stored capability,
requires an exact parameter shape, and is authorized through the same policy
and single-use approval path as chat and memory operations. This module only
authorizes an action; it never executes it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.api.errors import InvalidRequest
from src.api.policy import AuthorizationResult, authorize
from src.api.security import Capability, Principal


@dataclass(frozen=True)
class ActionSpec:
    name: str
    capability: Capability
    required_parameters: tuple[str, ...]
    approval_required: bool
    side_effects: str


@dataclass(frozen=True)
class AuthorizedAction:
    action: str
    resource: str
    parameters: dict[str, str]
    result: AuthorizationResult


ACTION_SPECS: dict[str, ActionSpec] = {
    "terminal.execute": ActionSpec(
        name="terminal.execute",
        capability=Capability.TERMINAL,
        required_parameters=("target", "command_hash"),
        approval_required=True,
        side_effects="Runs a command in the exact target execution environment.",
    ),
    "external_message.send": ActionSpec(
        name="external_message.send",
        capability=Capability.EXTERNAL_MESSAGE,
        required_parameters=("channel", "recipient", "content_hash"),
        approval_required=True,
        side_effects="Sends an external message to the exact channel and recipient.",
    ),
    "file.write": ActionSpec(
        name="file.write",
        capability=Capability.FILES,
        required_parameters=("path", "content_hash"),
        approval_required=True,
        side_effects="Creates or overwrites the exact file path with the exact content.",
    ),
    "file.delete": ActionSpec(
        name="file.delete",
        capability=Capability.FILES,
        required_parameters=("path",),
        approval_required=True,
        side_effects="Deletes the exact file path.",
    ),
    "public.publish": ActionSpec(
        name="public.publish",
        capability=Capability.EXTERNAL_MESSAGE,
        required_parameters=("channel", "content_hash"),
        approval_required=True,
        side_effects="Publishes the exact content on the public channel.",
    ),
}

MAX_RESOURCE_LENGTH = 256


def side_effects_for_action(action: str) -> str:
    spec = ACTION_SPECS.get(action)
    if spec is None:
        return "Performs a consequential external action."
    return spec.side_effects


def _require_exact_value(value: Any, label: str, *, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidRequest(f"A {label} is required.")
    if value != value.strip():
        raise InvalidRequest(f"The {label} must not have leading or trailing spaces.")
    if len(value) > max_length or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise InvalidRequest(f"The {label} is invalid.")
    return value


def _require_exact_hash(value: Any, label: str) -> str:
    clean = _require_exact_value(value, label, max_length=128)
    if any(char.isspace() for char in clean):
        raise InvalidRequest(f"The {label} is invalid.")
    return clean


def validate_action_parameters(action_name: str, raw: Mapping[str, Any]) -> dict[str, str]:
    spec = ACTION_SPECS.get(action_name)
    if spec is None:
        raise InvalidRequest("Unknown action type.")
    if not isinstance(raw, Mapping):
        raise InvalidRequest("Action parameters must be an object.")
    provided = {key: value for key, value in raw.items() if value is not None}
    expected = set(spec.required_parameters)
    if set(provided) != expected:
        missing = sorted(expected - set(provided))
        extra = sorted(set(provided) - expected)
        if missing:
            raise InvalidRequest(f"Missing required action parameter: {missing[0]}.")
        raise InvalidRequest(f"Unexpected action parameter: {extra[0]}.")
    cleaned: dict[str, str] = {}
    for key in spec.required_parameters:
        label = key.replace("_", " ")
        if key.endswith("_hash"):
            cleaned[key] = _require_exact_hash(provided[key], label)
        else:
            limit = 200 if key == "path" else 256
            if key in {"channel"}:
                limit = 64
            cleaned[key] = _require_exact_value(provided[key], label, max_length=limit)
    return cleaned


def resource_for_action(action_name: str, parameters: Mapping[str, str]) -> str:
    spec = ACTION_SPECS.get(action_name)
    if spec is None:
        raise InvalidRequest("Unknown action type.")
    if action_name == "terminal.execute":
        resource = f"terminal:{parameters['target']}"
    elif action_name == "external_message.send":
        resource = f"message:{parameters['channel']}:{parameters['recipient']}"
    elif action_name in {"file.write", "file.delete"}:
        resource = f"file:{parameters['path']}"
    elif action_name == "public.publish":
        resource = f"public:{parameters['channel']}"
    else:  # pragma: no cover - registry entries are covered above
        raise InvalidRequest("Unknown action type.")
    if len(resource) > MAX_RESOURCE_LENGTH:
        raise InvalidRequest("The action resource is too long.")
    return resource


async def authorize_registered_action(
    session: AsyncSession,
    principal: Principal,
    action_name: str,
    raw_parameters: Mapping[str, Any],
    *,
    approval_service: object | None,
) -> AuthorizedAction:
    """Authorize one registered action and consume one exact approval if required."""
    spec = ACTION_SPECS.get(action_name)
    if spec is None:
        raise InvalidRequest("Unknown action type.")
    parameters = validate_action_parameters(action_name, raw_parameters)
    resource = resource_for_action(action_name, parameters)
    result = await authorize(
        session,
        principal,
        spec.capability,
        resource=resource,
        action=spec.name,
        approval_required=spec.approval_required,
        approval=approval_service,  # type: ignore[arg-type]
        approval_parameters=parameters,
    )
    return AuthorizedAction(
        action=spec.name,
        resource=resource,
        parameters=parameters,
        result=result,
    )
