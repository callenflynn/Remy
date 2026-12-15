from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class VmCommand:
    command: str
    timeout_seconds: int = 60


@dataclass(frozen=True)
class VmResult:
    exit_code: int
    stdout: str
    stderr: str


class VmBridge(Protocol):
    async def execute(self, command: VmCommand) -> VmResult: ...


class IncusVmBridge:
    """Boundary for a future Incus/LXD or Firecracker-backed executor."""

    async def execute(self, command: VmCommand) -> VmResult:
        raise NotImplementedError(
            "VM execution is not wired yet. Connect an authorized Incus or Firecracker bridge here."
        )
