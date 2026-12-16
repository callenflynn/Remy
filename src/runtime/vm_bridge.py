from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

INSTANCE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
MAX_COMMAND_LENGTH = 20_000
MAX_TIMEOUT_SECONDS = 3600


class VmUnavailable(RuntimeError):
    """Raised when no VM backend is configured or the VM binary is unavailable."""


class VmExecutionError(RuntimeError):
    """Raised when the VM command cannot be started or times out."""


@dataclass(frozen=True)
class VmCommand:
    command: str
    timeout_seconds: int = 60
    instance: str | None = None


@dataclass(frozen=True)
class VmResult:
    exit_code: int
    stdout: str
    stderr: str


class VmBridge(Protocol):
    async def execute(self, command: VmCommand) -> VmResult: ...


Runner = Callable[[list[str], float], Awaitable[tuple[int, bytes, bytes]]]


async def _run_subprocess(argv: list[str], timeout: float) -> tuple[int, bytes, bytes]:
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise VmUnavailable("The configured Incus binary is not installed.") from exc
    except OSError as exc:
        raise VmExecutionError("The VM command could not be started.") from exc
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError as exc:
        process.kill()
        await process.wait()
        raise VmExecutionError("The VM command timed out.") from exc
    return int(process.returncode or 0), stdout, stderr


class IncusVmBridge:
    """Execute shell commands inside a pre-provisioned Incus instance.

    The bridge never creates or deletes instances. Authorization and approval are
    enforced by the caller before ``execute`` is invoked.
    """

    def __init__(
        self,
        *,
        binary: str = "incus",
        default_instance: str | None = None,
        runner: Runner | None = None,
    ) -> None:
        self._binary = binary
        self._default_instance = default_instance
        self._runner = runner or _run_subprocess

    def _validated_instance(self, command: VmCommand) -> str:
        instance = command.instance or self._default_instance
        if not instance:
            raise VmUnavailable("No Incus instance is configured for VM execution.")
        if not INSTANCE_PATTERN.fullmatch(instance):
            raise VmExecutionError("The Incus instance name is invalid.")
        return instance

    async def execute(self, command: VmCommand) -> VmResult:
        instance = self._validated_instance(command)
        script = command.command
        if not script or not script.strip():
            raise VmExecutionError("A VM command is required.")
        if len(script) > MAX_COMMAND_LENGTH:
            raise VmExecutionError("The VM command is too long.")
        timeout = int(command.timeout_seconds)
        if timeout < 1 or timeout > MAX_TIMEOUT_SECONDS:
            raise VmExecutionError("The VM timeout is out of range.")
        argv = [self._binary, "exec", instance, "--", "sh", "-lc", script]
        exit_code, stdout, stderr = await self._runner(argv, float(timeout))
        return VmResult(
            exit_code=exit_code,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )
