import type {
  ApiClient,
  Approval,
  Artifact,
  ArtifactStreamInput,
  ChatStreamInput,
  Conversation,
  MeResponse,
  MemoryProposeInput,
  MemoryRecord,
  MemoryUpdateInput,
  MessageRecord,
  SSEEvent,
  SetupInput,
  SetupModelsInput,
  SetupStatus,
} from "./types";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function apiBaseUrl(): string {
  const configured = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/+$/, "");
  const localDefaults = new Set(["", "http://localhost:8000", "http://127.0.0.1:8000"]);
  if (typeof window !== "undefined" && localDefaults.has(configured)) {
    return `${window.location.protocol}//${window.location.hostname}:8000`;
  }
  return configured || "http://localhost:8000";
}

export function parseSSEFrame(frame: string): SSEEvent | null {
  const lines = frame.split(/\r?\n/);
  let eventName = "";
  const dataLines: string[] = [];
  for (const line of lines) {
    if (line.startsWith("event:")) {
      eventName = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trim());
    }
  }
  if (!eventName && dataLines.length === 0) return null;
  if (!eventName) throw new Error("SSE frame is missing an event type.");
  let payload: unknown;
  try {
    payload = JSON.parse(dataLines.join("\n"));
  } catch {
    throw new Error("SSE frame data is not valid JSON.");
  }
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("SSE frame data must be a JSON object.");
  }
  return { event: eventName, data: payload as Record<string, unknown> };
}

async function consumeSSE(
  response: Response,
  onEvent: (event: SSEEvent) => void,
): Promise<void> {
  if (!response.body) {
    throw new ApiError(response.status, "The API returned no event stream.");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? "";
      for (const rawFrame of frames) {
        const frame = rawFrame.trim();
        if (!frame) continue;
        let parsed: SSEEvent | null;
        try {
          parsed = parseSSEFrame(frame);
        } catch {
          onEvent({
            event: "error",
            data: {
              code: "malformed_event",
              message: "The server sent an unreadable stream event.",
              terminal: true,
            },
          });
          await reader.cancel().catch(() => undefined);
          return;
        }
        if (parsed) {
          onEvent(parsed);
          if (parsed.event === "error" && parsed.data.terminal === true) {
            await reader.cancel().catch(() => undefined);
            return;
          }
        }
      }
      if (done) break;
    }
    const trailing = buffer.trim();
    if (trailing) {
      try {
        const parsed = parseSSEFrame(trailing);
        if (parsed) onEvent(parsed);
      } catch {
        onEvent({
          event: "error",
          data: {
            code: "malformed_event",
            message: "The server sent an unreadable stream event.",
            terminal: true,
          },
        });
      }
    }
  } finally {
    reader.releaseLock();
  }
}

async function errorDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail.trim()) return body.detail;
  } catch {
    // Fall through to a stable generic message.
  }
  if (response.status === 401) return "Authentication is required.";
  if (response.status === 403) return "You are not authorized to perform this action.";
  if (response.status === 404) return "The requested resource was not found.";
  if (response.status === 503) return "The service is temporarily unavailable.";
  return "The request could not be completed.";
}

export class RemyApi implements ApiClient {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;

  constructor(options?: { baseUrl?: string; fetchImpl?: typeof fetch }) {
    this.baseUrl = (options?.baseUrl ?? apiBaseUrl()).replace(/\/+$/, "");
    // Some browser extensions wrap fetch and require the original global
    // receiver. Bind the default function before passing it around.
    this.fetchImpl = options?.fetchImpl ?? globalThis.fetch.bind(globalThis);
  }

  private headers(extra?: Record<string, string>): Record<string, string> {
    return { ...(extra ?? {}) };
  }

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const url = `${this.baseUrl}${path}`;
    if (process.env.NODE_ENV !== "production") {
      console.info("[Remy API] request", { method: init?.method ?? "GET", url });
    }
    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        ...init,
        credentials: "include",
        headers: this.headers(init?.headers as Record<string, string> | undefined),
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") throw error;
      console.error("[Remy API] network failure", {
        method: init?.method ?? "GET",
        url,
        error,
        hint: "Check that the API is running and NEXT_PUBLIC_API_URL is reachable from this browser.",
      });
      throw new ApiError(0, "The API could not be reached.");
    }
    if (process.env.NODE_ENV !== "production") {
      console.info("[Remy API] response", {
        method: init?.method ?? "GET",
        url,
        status: response.status,
      });
    }
    if (!response.ok) {
      throw new ApiError(response.status, await errorDetail(response));
    }
    if (response.status === 204) return undefined as T;
    return (await response.json()) as T;
  }

  private async stream(
    path: string,
    body: unknown,
    signal: AbortSignal | undefined,
    onEvent: (event: SSEEvent) => void,
  ): Promise<void> {
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method: "POST",
        credentials: "include",
        headers: this.headers({
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        }),
        body: JSON.stringify(body),
        signal,
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") throw error;
      throw new ApiError(0, "The API could not be reached.");
    }
    if (!response.ok) {
      throw new ApiError(response.status, await errorDetail(response));
    }
    await consumeSSE(response, onEvent);
  }

  getSetupStatus(): Promise<SetupStatus> {
    return this.request<SetupStatus>("/v1/setup/status");
  }

  async discoverModels(input: SetupModelsInput): Promise<string[]> {
    const result = await this.request<{ models: string[] }>("/v1/setup/models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
    return result.models;
  }

  completeSetup(input: SetupInput): Promise<MeResponse> {
    return this.request<MeResponse>("/v1/setup/complete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
  }

  login(username: string, password: string): Promise<MeResponse> {
    return this.request<MeResponse>("/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
  }

  async logout(): Promise<void> {
    await this.request<void>("/v1/auth/logout", { method: "POST" });
  }

  getMe(): Promise<MeResponse> {
    return this.request<MeResponse>("/v1/me");
  }

  listConversations(includeArchived = false): Promise<Conversation[]> {
    return this.request<Conversation[]>(
      `/v1/memory/conversations${includeArchived ? "?include_archived=true" : ""}`,
    );
  }

  createConversation(title = "New conversation"): Promise<Conversation> {
    return this.request<Conversation>("/v1/memory/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
  }

  renameConversation(id: string, title: string): Promise<Conversation> {
    return this.request<Conversation>(`/v1/memory/conversations/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
  }

  archiveConversation(id: string): Promise<Conversation> {
    return this.request<Conversation>(`/v1/memory/conversations/${id}/archive`, {
      method: "POST",
    });
  }

  restoreConversation(id: string): Promise<Conversation> {
    return this.request<Conversation>(`/v1/memory/conversations/${id}/restore`, {
      method: "POST",
    });
  }

  async deleteConversation(id: string): Promise<void> {
    await this.request<void>(`/v1/memory/conversations/${id}`, { method: "DELETE" });
  }

  listMessages(conversationId: string): Promise<MessageRecord[]> {
    return this.request<MessageRecord[]>(
      `/v1/memory/conversations/${conversationId}/messages`,
    );
  }

  appendMessage(
    conversationId: string,
    input: { role: "user" | "assistant"; content: string; provenance?: string; source?: string },
  ): Promise<MessageRecord> {
    return this.request<MessageRecord>(
      `/v1/memory/conversations/${conversationId}/messages`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          role: input.role,
          content: input.content,
          provenance: input.provenance ?? "stated",
          source: input.source ?? "web",
        }),
      },
    );
  }

  async streamChat(input: ChatStreamInput): Promise<void> {
    await this.stream(
      "/v1/chat/stream",
      {
        conversation_id: input.conversationId,
        request_id: input.requestId,
        messages: input.messages,
      },
      input.signal,
      input.onEvent,
    );
  }

  async streamArtifact(input: ArtifactStreamInput): Promise<void> {
    await this.stream("/v1/artifacts/stream", input.payload, input.signal, input.onEvent);
  }

  listApprovals(params?: { conversationId?: string; status?: string }): Promise<Approval[]> {
    const search = new URLSearchParams();
    if (params?.conversationId) search.set("conversation_id", params.conversationId);
    if (params?.status) search.set("status", params.status);
    const query = search.toString();
    return this.request<Approval[]>(`/v1/approvals${query ? `?${query}` : ""}`);
  }

  decideApproval(
    id: string,
    decision: "approve" | "deny",
    reason?: string,
  ): Promise<Approval> {
    return this.request<Approval>(`/v1/approvals/${id}/${decision}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(reason ? { reason } : {}),
    });
  }

  listRecentMemories(conversationId: string, includeProposed = true): Promise<MemoryRecord[]> {
    const search = new URLSearchParams({
      conversation_id: conversationId,
      include_proposed: String(includeProposed),
    });
    return this.request<MemoryRecord[]>(`/v1/memory/agent/recent?${search.toString()}`);
  }

  listArchivedMemories(
    conversationId: string,
    includeProposed = true,
  ): Promise<MemoryRecord[]> {
    const search = new URLSearchParams({
      conversation_id: conversationId,
      include_proposed: String(includeProposed),
    });
    return this.request<MemoryRecord[]>(`/v1/memory/agent/archived?${search.toString()}`);
  }

  searchMemories(
    query: string,
    conversationId?: string,
    includeArchived = false,
  ): Promise<MemoryRecord[]> {
    const search = new URLSearchParams({
      q: query,
      include_archived: String(includeArchived),
    });
    if (conversationId) search.set("conversation_id", conversationId);
    return this.request<MemoryRecord[]>(`/v1/memory/agent/search?${search.toString()}`);
  }

  proposeMemory(input: MemoryProposeInput): Promise<MemoryRecord> {
    return this.request<MemoryRecord>("/v1/memory/agent/propose", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
  }

  commitMemory(id: string): Promise<MemoryRecord> {
    return this.request<MemoryRecord>(`/v1/memory/agent/records/${id}/commit`, {
      method: "POST",
    });
  }

  correctMemory(id: string, input: MemoryUpdateInput): Promise<MemoryRecord> {
    return this.request<MemoryRecord>(`/v1/memory/agent/records/${id}/correct`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
  }

  disputeMemory(id: string, reason: string): Promise<MemoryRecord> {
    return this.request<MemoryRecord>(`/v1/memory/agent/records/${id}/dispute`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason }),
    });
  }

  archiveMemory(id: string): Promise<MemoryRecord> {
    return this.request<MemoryRecord>(`/v1/memory/agent/records/${id}/archive`, {
      method: "POST",
    });
  }

  restoreMemory(id: string): Promise<MemoryRecord> {
    return this.request<MemoryRecord>(`/v1/memory/agent/records/${id}/restore`, {
      method: "POST",
    });
  }

  async deleteMemory(id: string): Promise<void> {
    await this.request<void>(`/v1/memory/agent/records/${id}`, { method: "DELETE" });
  }

  exportMemories(
    conversationId: string,
    includeArchived = true,
  ): Promise<{ conversation_id: string; record_count: number; records: MemoryRecord[] }> {
    const search = new URLSearchParams({
      conversation_id: conversationId,
      include_archived: String(includeArchived),
    });
    return this.request(`/v1/memory/agent/export?${search.toString()}`);
  }

  listArtifacts(conversationId: string): Promise<Artifact[]> {
    const search = new URLSearchParams({ conversation_id: conversationId });
    return this.request<Artifact[]>(`/v1/artifacts?${search.toString()}`);
  }

  getArtifact(id: string): Promise<Artifact> {
    return this.request<Artifact>(`/v1/artifacts/${id}`);
  }

  async deleteArtifact(id: string): Promise<void> {
    await this.request<void>(`/v1/artifacts/${id}`, { method: "DELETE" });
  }

  retryArtifact(id: string): Promise<Artifact> {
    return this.request<Artifact>(`/v1/artifacts/${id}/retry`, { method: "POST" });
  }

  exportArtifact(id: string): Promise<Artifact> {
    return this.request<Artifact>(`/v1/artifacts/${id}/export`);
  }

  async getArtifactImage(
    id: string,
    signal?: AbortSignal,
  ): Promise<{ url: string; mediaType: string }> {
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/v1/artifacts/${id}/content`, {
        credentials: "include",
        headers: this.headers(),
        signal,
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") throw error;
      throw new ApiError(0, "The API could not be reached.");
    }
    if (!response.ok) {
      throw new ApiError(response.status, await errorDetail(response));
    }
    const blob = await response.blob();
    const mediaType = response.headers.get("content-type") ?? blob.type ?? "image/png";
    return { url: URL.createObjectURL(blob), mediaType };
  }
}

export function createApiClient(): ApiClient {
  return new RemyApi();
}
