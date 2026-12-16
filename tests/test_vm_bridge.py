from __future__ import annotations

import pytest

from src.runtime.vm_bridge import (
    IncusVmBridge,
    VmCommand,
    VmExecutionError,
    VmUnavailable,
)


async def test_incus_bridge_runs_command_in_configured_instance() -> None:
    captured: list[list[str]] = []

    async def runner(argv: list[str], timeout: float):
        captured.append(argv)
        assert timeout == 12.0
        return 0, b"hello\n", b""

    bridge = IncusVmBridge(default_instance="remy-vm", runner=runner)
    result = await bridge.execute(VmCommand(command="echo hello", timeout_seconds=12))
    assert result.exit_code == 0
    assert result.stdout == "hello\n"
    assert result.stderr == ""
    assert captured == [
        ["incus", "exec", "remy-vm", "--", "sh", "-lc", "echo hello"]
    ]


async def test_incus_bridge_requires_instance_and_valid_inputs() -> None:
    bridge = IncusVmBridge(runner=lambda argv, timeout: None)  # type: ignore[arg-type]
    with pytest.raises(VmUnavailable):
        await bridge.execute(VmCommand(command="echo hi"))
    with pytest.raises(VmExecutionError):
        await IncusVmBridge(default_instance="bad instance").execute(
            VmCommand(command="echo hi")
        )
    with pytest.raises(VmExecutionError):
        await IncusVmBridge(default_instance="vm").execute(VmCommand(command="  "))
    with pytest.raises(VmExecutionError):
        await IncusVmBridge(default_instance="vm").execute(
            VmCommand(command="echo hi", timeout_seconds=0)
        )


async def test_incus_bridge_propagates_exit_code_and_missing_binary() -> None:
    async def failing_runner(argv: list[str], timeout: float):
        del argv, timeout
        return 7, b"", b"not found"

    result = await IncusVmBridge(
        default_instance="vm", runner=failing_runner
    ).execute(VmCommand(command="false"))
    assert result.exit_code == 7
    assert result.stderr == "not found"

    with pytest.raises(VmUnavailable):
        await IncusVmBridge(
            binary="/nonexistent/incus-binary", default_instance="vm"
        ).execute(VmCommand(command="echo hi"))
