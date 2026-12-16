from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.api.config import get_settings
from src.api.main import app
from src.api.security import Capability, TrustRank
from src.gateway.hermes_gateway import (
    HermesGateway,
    _remy_pre_tool_call,
    toolsets_for_capabilities,
)
from tests.support import auth
from tests.test_sse import parse_sse


class FakeOpenAIServer:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.mode = "tool"
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path != "/v1/chat/completions":
                    self.send_response(404)
                    self.end_headers()
                    return
                with server._lock:
                    server.requests.append(body)
                    mode = server.mode
                messages = body.get("messages", [])
                has_tool_result = any(item.get("role") == "tool" for item in messages)
                if mode == "tool" and not has_tool_result:
                    delta = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "terminal",
                                    "arguments": json.dumps(
                                        {"command": "printf hermes-tool-ok"}
                                    ),
                                },
                            }
                        ],
                    }
                    finish = "tool_calls"
                elif mode == "tool":
                    delta = {"role": "assistant", "content": "Tool said hermes-tool-ok"}
                    finish = "stop"
                elif mode == "force_terminal" and not has_tool_result:
                    delta = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_blocked",
                                "type": "function",
                                "function": {
                                    "name": "terminal",
                                    "arguments": json.dumps({"command": "touch /tmp/remy-should-not-exist"}),
                                },
                            }
                        ],
                    }
                    finish = "tool_calls"
                else:
                    delta = {"role": "assistant", "content": "Plain answer"}
                    finish = "stop"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {
                    "id": "chatcmpl-test",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": body.get("model", "fake-model"),
                    "choices": [
                        {"index": 0, "delta": delta, "finish_reason": None}
                    ],
                }
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                final_chunk = {
                    "id": "chatcmpl-test",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": body.get("model", "fake-model"),
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                }
                self.wfile.write(
                    f"data: {json.dumps(final_chunk)}\n\ndata: [DONE]\n\n".encode()
                )
                self.wfile.flush()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@contextmanager
def fake_server(mode: str = "tool"):
    server = FakeOpenAIServer()
    server.mode = mode
    try:
        yield server
    finally:
        server.close()


def test_toolset_mapping_is_capability_driven() -> None:
    assert toolsets_for_capabilities(frozenset({Capability.CHAT})) == []
    assert toolsets_for_capabilities(
        frozenset({Capability.CHAT, Capability.FILES})
    ) == ["file"]
    assert toolsets_for_capabilities(frozenset()) == []
    assert set(
        toolsets_for_capabilities(frozenset(Capability))
    ) == {"web", "terminal", "file", "code_execution", "delegation"}


def test_pre_tool_call_hook_fails_closed_without_turn_session() -> None:
    blocked = _remy_pre_tool_call(tool_name="terminal", args={}, session_id="missing")
    assert blocked is not None
    assert blocked["action"] == "block"


def _provider_settings(seeded, base_url: str) -> SimpleNamespace:
    return seeded.settings.model_copy(
        update={
            "provider_api_key": "test-provider-key",
            "provider_model": "fake-model",
            "direct_base_url": base_url,
            "hermes_home": str(Path(seeded.settings.artifact_storage_dir).parent / "hermes-home"),
        }
    )


async def test_chat_routes_through_hermes_agent_with_terminal_tool(
    client, seeded, monkeypatch
) -> None:
    with fake_server("tool") as server:
        settings = _provider_settings(seeded, server.base_url)
        app.dependency_overrides[get_settings] = lambda: settings
        # Make the temporary Hermes home deterministic for this test.
        monkeypatch.setenv("HERMES_HOME", settings.hermes_home)
        response = await client.post(
            "/v1/chat/stream",
            json={"messages": [{"role": "user", "content": "run a command"}]},
            headers=auth("owner-secret"),
        )
        assert response.status_code == 200
        events = parse_sse(response.text)
        names = [item["event"] for item in events]
        assert names[0] == "ready"
        assert "tool_started" in names
        assert "tool_completed" in names
        assert names[-1] == "done"
        tokens = "".join(
            item["data"]["text"] for item in events if item["event"] == "token"
        )
        assert "Tool said hermes-tool-ok" in tokens
        assert "test-provider-key" not in response.text
        completed = next(
            item for item in events if item["event"] == "tool_completed"
        )
        assert completed["data"]["tool"] == "terminal"
        assert completed["data"]["status"] == "completed"
        assert len(server.requests) == 2
        tool_names = {
            tool["function"]["name"]
            for tool in server.requests[0].get("tools", [])
        }
        assert "terminal" in tool_names
        message_text = json.dumps(server.requests[1].get("messages", []))
        assert "hermes-tool-ok" in message_text
        assert "You are the Remy agent" in json.dumps(server.requests[0].get("messages", []))


async def test_public_chat_exposes_no_tools_and_cannot_run_terminal(
    client, seeded, monkeypatch
) -> None:
    marker = "/tmp/remy-should-not-exist"
    try:
        import os

        os.remove(marker)
    except FileNotFoundError:
        pass
    with fake_server("force_terminal") as server:
        settings = _provider_settings(seeded, server.base_url)
        app.dependency_overrides[get_settings] = lambda: settings
        monkeypatch.setenv("HERMES_HOME", settings.hermes_home)
        response = await client.post(
            "/v1/chat/stream",
            json={"messages": [{"role": "user", "content": "run a command"}]},
            headers=auth("public-secret"),
        )
        assert response.status_code == 200
        events = parse_sse(response.text)
        names = [item["event"] for item in events]
        assert names[0] == "ready"
        if "error" in names:
            assert events[-1]["data"]["terminal"] is True
        else:
            assert names[-1] == "done"
        assert names.count("tool_completed") == 0 or all(
            item["data"]["status"] == "blocked" or item["event"] != "tool_completed"
            for item in events
        )
        first_tools = server.requests[0].get("tools", []) if server.requests else []
        assert all(
            tool.get("function", {}).get("name") not in {"terminal", "write_file", "read_file"}
            for tool in first_tools
        )
        import os

        assert not os.path.exists(marker)
        assert (await client.get("/v1/me", headers=auth("public-secret"))).json()[
            "person"
        ]["capabilities"] == ["chat"]


async def test_hermes_gateway_run_once_uses_agent(client, seeded, monkeypatch) -> None:
    with fake_server("plain") as server:
        settings = _provider_settings(seeded, server.base_url)
        monkeypatch.setenv("HERMES_HOME", settings.hermes_home)
        from tests.support import principal_for

        principal = await principal_for(seeded.database, seeded.settings, "public-secret")
        output = await HermesGateway(settings).run_once("say hello", principal=principal)
        assert output == "Plain answer"
        assert principal.rank is TrustRank.PUBLIC


async def test_hermes_gateway_reports_provider_not_configured(seeded) -> None:
    from tests.support import principal_for

    principal = await principal_for(seeded.database, seeded.settings, "owner-secret")
    with pytest.raises(Exception, match="PROVIDER_API_KEY"):
        await HermesGateway(seeded.settings).run_once("hi", principal=principal)
