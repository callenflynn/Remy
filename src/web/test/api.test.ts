import { describe, expect, it, vi } from "vitest";

import { ApiError, RemyApi, parseSSEFrame } from "../lib/api";
import type { SSEEvent } from "../lib/types";

function streamResponse(chunks: string[], status = 200): Response {
  const encoder = new TextEncoder();
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
        controller.close();
      },
    }),
    { status, headers: { "content-type": "text/event-stream" } },
  );
}

describe("SSE parsing and API client", () => {
  it("parses typed frames and rejects malformed frames", () => {
    const parsed = parseSSEFrame('event: token\ndata: {"text":"hi","request_id":"r1"}');
    expect(parsed).toEqual({ event: "token", data: { text: "hi", request_id: "r1" } });
    expect(parseSSEFrame(": keep-alive")).toBeNull();
    expect(() => parseSSEFrame('data: {"text":"hi"}')).toThrow(/event type/);
    expect(() => parseSSEFrame("event: token\ndata: not-json")).toThrow(/valid JSON/);
    expect(() => parseSSEFrame('event: token\ndata: ["array"]')).toThrow(/JSON object/);
  });

  it("streams chunked SSE with session credentials and stops on malformed frames", async () => {
    const fetchImpl = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      expect(String(url)).toBe("http://api.test/v1/chat/stream");
      const headers = init?.headers as Record<string, string>;
      expect(init?.credentials).toBe("include");
      expect(headers.Authorization).toBeUndefined();
      return streamResponse([
        'event: ready\ndata: {"status":"connected"}\n\n',
        'event: token\ndata: {"text":"Hel"}\n\nevent: token\ndata: {"text":"lo"}\n\n',
        'event: done\ndata: {"status":"complete","terminal":true}\n\n',
      ]);
    });
    const client = new RemyApi({
      baseUrl: "http://api.test",
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    const events: SSEEvent[] = [];
    await client.streamChat({
      conversationId: "conv-1",
      requestId: "req-1",
      messages: [{ role: "user", content: "hi" }],
      onEvent: (event) => events.push(event),
    });
    expect(events.map((event) => event.event)).toEqual(["ready", "token", "token", "done"]);
    expect(events.filter((event) => event.event === "token").map((event) => event.data.text)).toEqual([
      "Hel",
      "lo",
    ]);

    const malformedFetch = vi.fn(async () =>
      streamResponse([
        'event: token\ndata: {"text":"ok"}\n\n',
        "event: token\ndata: {broken\n\n",
        'event: done\ndata: {"status":"complete"}\n\n',
      ]),
    );
    const malformedClient = new RemyApi({
      baseUrl: "http://api.test",
      fetchImpl: malformedFetch as unknown as typeof fetch,
    });
    const malformedEvents: SSEEvent[] = [];
    await malformedClient.streamChat({
      conversationId: null,
      requestId: "req-2",
      messages: [{ role: "user", content: "hi" }],
      onEvent: (event) => malformedEvents.push(event),
    });
    expect(malformedEvents.map((event) => event.event)).toEqual(["token", "error"]);
    expect(malformedEvents[1].data.code).toBe("malformed_event");
    expect(malformedEvents[1].data.terminal).toBe(true);
  });

  it("returns safe API errors without exposing tokens or raw response bodies", async () => {
    const fetchImpl = vi.fn(async () =>
      new Response(JSON.stringify({ detail: "Owner approval is required." }), {
        status: 403,
        headers: { "content-type": "application/json" },
      }),
    );
    const client = new RemyApi({
      baseUrl: "http://api.test",
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    await expect(client.listConversations()).rejects.toMatchObject({
      status: 403,
      message: "Owner approval is required.",
    });

    const vagueFetch = vi.fn(async () => new Response("stack trace sk-secret", { status: 500 }));
    const vagueClient = new RemyApi({
      baseUrl: "http://api.test",
      fetchImpl: vagueFetch as unknown as typeof fetch,
    });
    try {
      await vagueClient.getMe();
      throw new Error("expected failure");
    } catch (error) {
      expect(error).toBeInstanceOf(ApiError);
      expect((error as ApiError).status).toBe(500);
      expect((error as ApiError).message).not.toContain("sk-secret");
    }
  });

  it("logs in and out with cookie credentials and JSON payloads", async () => {
    const me = {
      person: {
        id: "p1",
        subject_id: "owner",
        trust_rank: 0,
        is_owner: true,
        capabilities: ["chat"],
        is_delegated: false,
      },
      providers: {
        chat: { configured: false, provider: null, model: null },
        images: { configured: false, provider: null, model: null },
        connectors: {},
      },
    };
    const fetchImpl = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      expect(init?.credentials).toBe("include");
      if (String(url) === "http://api.test/v1/auth/login") {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toEqual({
          username: "owner",
          password: "correct-password",
        });
        return new Response(JSON.stringify(me), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      expect(String(url)).toBe("http://api.test/v1/auth/logout");
      expect(init?.method).toBe("POST");
      return new Response(null, { status: 204 });
    });
    const client = new RemyApi({
      baseUrl: "http://api.test",
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    const result = await client.login("owner", "correct-password");
    expect(result.person.subject_id).toBe("owner");
    await client.logout();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("fetches authenticated artifact image bytes as an object URL", async () => {
    const fetchImpl = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      expect(String(url)).toBe("http://api.test/v1/artifacts/art-1/content");
      const headers = init?.headers as Record<string, string>;
      expect(init?.credentials).toBe("include");
      expect(headers.Authorization).toBeUndefined();
      return new Response(new Uint8Array([137, 80, 78, 71]), {
        status: 200,
        headers: { "content-type": "image/png" },
      });
    });
    const client = new RemyApi({
      baseUrl: "http://api.test",
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    const result = await client.getArtifactImage("art-1");
    expect(result.url).toBe("blob:mock-artifact");
    expect(result.mediaType).toBe("image/png");
  });
});
