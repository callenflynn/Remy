import { vi } from "vitest";

import { ApiError } from "../lib/api";
import type {
  ApiClient,
  Approval,
  Artifact,
  ArtifactStreamInput,
  ChatStreamInput,
  Conversation,
  MeResponse,
  MemoryRecord,
  MessageRecord,
  PersonStatus,
  ProviderStatus,
  SetupInput,
  SetupStatus,
} from "../lib/types";

export const ownerPerson: PersonStatus = {
  id: "person-owner",
  subject_id: "owner",
  trust_rank: 0,
  is_owner: true,
  capabilities: [
    "chat",
    "memory:read",
    "memory:write",
    "terminal",
    "profile:admin",
    "connector:admin",
  ],
  is_delegated: false,
};

export const trustedPerson: PersonStatus = {
  id: "person-friend",
  subject_id: "friend",
  trust_rank: 1,
  is_owner: false,
  capabilities: ["chat", "memory:read", "memory:write"],
  is_delegated: false,
};

export const readOnlyTrustedPerson: PersonStatus = {
  id: "person-friend",
  subject_id: "friend",
  trust_rank: 1,
  is_owner: false,
  capabilities: ["chat", "memory:read"],
  is_delegated: false,
};

export const publicPerson: PersonStatus = {
  id: "person-public",
  subject_id: "public",
  trust_rank: 2,
  is_owner: false,
  capabilities: ["chat"],
  is_delegated: false,
};

export function makeMe(
  person: PersonStatus = ownerPerson,
  providers?: Partial<ProviderStatus>,
): MeResponse {
  return {
    person,
    providers: {
      chat: providers?.chat ?? { configured: false, provider: null, model: null },
      images: providers?.images ?? { configured: false, provider: null, model: null },
      connectors: providers?.connectors ?? {},
    },
  };
}

export function makeConversation(
  id: string,
  title: string,
  overrides: Partial<Conversation> = {},
): Conversation {
  const now = "2026-12-16T10:00:00.000Z";
  return {
    id,
    owner_person_id: ownerPerson.id,
    title,
    created_at: now,
    updated_at: now,
    archived_at: null,
    ...overrides,
  };
}

export function makeMessage(
  id: string,
  conversationId: string,
  role: "user" | "assistant",
  content: string,
  overrides: Partial<MessageRecord> = {},
): MessageRecord {
  return {
    id,
    conversation_id: conversationId,
    actor_person_id: role === "user" ? ownerPerson.id : ownerPerson.id,
    role,
    content,
    provenance: "stated",
    source: "web",
    observed_at: "2026-12-16T10:00:00.000Z",
    created_at: "2026-12-16T10:00:00.000Z",
    ...overrides,
  };
}

export function makeApproval(id: string, overrides: Partial<Approval> = {}): Approval {
  return {
    id,
    requested_by_person_id: "person-friend",
    action: "external_message.send",
    resource: "channel:email:friend@example.test",
    parameters: { recipient: "friend@example.test", content_hash: "abc123" },
    reason: "Send a project update",
    status: "pending",
    created_at: "2026-12-16T10:00:00.000Z",
    expires_at: "2026-12-16T11:00:00.000Z",
    decided_at: null,
    decided_by_person_id: null,
    decision_reason: null,
    consumed_at: null,
    conversation_id: "conv-a",
    side_effects: "Sends one external message.",
    ...overrides,
  };
}

export function makeMemory(
  id: string,
  conversationId: string,
  overrides: Partial<MemoryRecord> = {},
): MemoryRecord {
  return {
    id,
    owner_person_id: ownerPerson.id,
    conversation_id: conversationId,
    source_message_id: null,
    source_reference: "chat:turn:1",
    created_by_person_id: ownerPerson.id,
    updated_by_person_id: ownerPerson.id,
    content: "Remembered content",
    structured_value: null,
    memory_type: "note",
    importance: 1,
    confidence: 0.8,
    provenance: "stated",
    claim_status: "stated",
    review_state: "committed",
    state: "active",
    observed_at: "2026-12-16T09:00:00.000Z",
    created_at: "2026-12-16T09:00:00.000Z",
    updated_at: "2026-12-16T09:00:00.000Z",
    archived_at: null,
    deleted_at: null,
    corrected_at: null,
    correction_reference: null,
    reviewed_at: null,
    dispute_reason: null,
    ...overrides,
  };
}

export function makeArtifact(id: string, conversationId: string, overrides: Partial<Artifact> = {}): Artifact {
  return {
    id,
    owner_person_id: ownerPerson.id,
    conversation_id: conversationId,
    source_message_id: null,
    artifact_type: "text",
    title: "Artifact",
    payload: { content: "Text artifact" },
    provenance: "chat",
    status: "ready",
    error_code: null,
    error_message: null,
    provider: null,
    model: null,
    alt_text: null,
    content_url: null,
    created_at: "2026-12-16T10:00:00.000Z",
    updated_at: "2026-12-16T10:00:00.000Z",
    ...overrides,
  };
}

export interface MockApiOptions {
  me?: MeResponse;
  conversations?: Conversation[];
  messages?: Record<string, MessageRecord[]>;
  approvals?: Approval[];
  recentMemories?: Record<string, MemoryRecord[]>;
  archivedMemories?: Record<string, MemoryRecord[]>;
  artifacts?: Record<string, Artifact[]>;
  streamChat?: ApiClient["streamChat"];
  streamArtifact?: ApiClient["streamArtifact"];
  imageResult?: { url: string; mediaType: string };
  retryResult?: (artifact: Artifact) => Artifact;
  unauthenticated?: boolean;
  login?: ApiClient["login"];
  setupRequired?: boolean;
  discoveredModels?: string[];
}

export function createMockApi(options: MockApiOptions = {}): { api: ApiClient } {
  let counter = 0;
  let signedIn = !options.unauthenticated;
  const me = options.me ?? makeMe();
  let setupRequired = options.setupRequired ?? false;
  const personId = me.person.id;
  let conversations = [...(options.conversations ?? [])];
  const messages: Record<string, MessageRecord[]> = { ...(options.messages ?? {}) };
  let approvals = [...(options.approvals ?? [])];
  const recent: Record<string, MemoryRecord[]> = { ...(options.recentMemories ?? {}) };
  const archived: Record<string, MemoryRecord[]> = { ...(options.archivedMemories ?? {}) };
  const artifactsByConversation: Record<string, Artifact[]> = {
    ...(options.artifacts ?? {}),
  };

  function findMemory(id: string): { record: MemoryRecord; list: MemoryRecord[] } | null {
    for (const list of [...Object.values(recent), ...Object.values(archived)]) {
      const record = list.find((item) => item.id === id);
      if (record) return { record, list };
    }
    return null;
  }

  function findArtifact(id: string): { artifact: Artifact; list: Artifact[] } | null {
    for (const list of Object.values(artifactsByConversation)) {
      const artifact = list.find((item) => item.id === id);
      if (artifact) return { artifact, list };
    }
    return null;
  }

  function moveMemory(record: MemoryRecord, destination: Record<string, MemoryRecord[]>) {
    for (const list of [...Object.values(recent), ...Object.values(archived)]) {
      const index = list.findIndex((item) => item.id === record.id);
      if (index >= 0) list.splice(index, 1);
    }
    const list = destination[record.conversation_id] ?? [];
    destination[record.conversation_id] = [...list, record];
  }

  const api: ApiClient = {
    discoverModels: vi.fn(async () => options.discoveredModels ?? ["mock-model"]),
    getSetupStatus: vi.fn(async (): Promise<SetupStatus> => ({
      setup_required: setupRequired,
      agent_name: "Remy",
      provider_configured: me.providers.chat.configured,
    })),
    completeSetup: vi.fn(async (_input: SetupInput) => {
      setupRequired = false;
      signedIn = true;
      return me;
    }),
    login: vi.fn(async (username: string, password: string) => {
      if (options.login) {
        const result = await options.login(username, password);
        signedIn = true;
        return result;
      }
      if (!username.trim() || password.length < 8) {
        throw new ApiError(401, "Invalid username or password.");
      }
      signedIn = true;
      return me;
    }),
    logout: vi.fn(async () => {
      signedIn = false;
    }),
    getMe: vi.fn(async () => {
      if (!signedIn) throw new ApiError(401, "Authentication is required.");
      return me;
    }),
    listConversations: vi.fn(async (includeArchived = false) =>
      conversations
        .filter((conversation) => includeArchived || !conversation.archived_at)
        .map((conversation) => ({ ...conversation })),
    ),
    createConversation: vi.fn(async (title = "New conversation") => {
      const conversation = makeConversation(`conv-created-${++counter}`, title);
      conversations.push(conversation);
      return { ...conversation };
    }),
    renameConversation: vi.fn(async (id, title) => {
      const conversation = conversations.find((item) => item.id === id);
      if (!conversation) throw new ApiError(404, "Conversation was not found.");
      conversation.title = title;
      conversation.updated_at = new Date().toISOString();
      return { ...conversation };
    }),
    archiveConversation: vi.fn(async (id) => {
      const conversation = conversations.find((item) => item.id === id);
      if (!conversation) throw new ApiError(404, "Conversation was not found.");
      conversation.archived_at = new Date().toISOString();
      conversation.updated_at = new Date().toISOString();
      return { ...conversation };
    }),
    restoreConversation: vi.fn(async (id) => {
      const conversation = conversations.find((item) => item.id === id);
      if (!conversation) throw new ApiError(404, "Conversation was not found.");
      conversation.archived_at = null;
      conversation.updated_at = new Date().toISOString();
      return { ...conversation };
    }),
    deleteConversation: vi.fn(async (id) => {
      conversations = conversations.filter((item) => item.id !== id);
    }),
    listMessages: vi.fn(async (conversationId) =>
      (messages[conversationId] ?? []).map((record) => ({ ...record })),
    ),
    appendMessage: vi.fn(async (conversationId, input) => {
      const record = makeMessage(
        `msg-${++counter}`,
        conversationId,
        input.role,
        input.content,
        { provenance: input.provenance ?? "stated", source: input.source ?? "web" },
      );
      messages[conversationId] = [...(messages[conversationId] ?? []), record];
      return record;
    }),
    streamChat:
      options.streamChat ??
      vi.fn(async (input: ChatStreamInput) => {
        const scope = {
          person_id: personId,
          conversation_id: input.conversationId,
          request_id: input.requestId,
        };
        input.onEvent({ event: "ready", data: { status: "connected", ...scope } });
        input.onEvent({
          event: "error",
          data: {
            code: "provider_not_configured",
            message: "Set PROVIDER_API_KEY and PROVIDER_MODEL before starting a chat.",
            terminal: true,
            ...scope,
          },
        });
      }),
    streamArtifact:
      options.streamArtifact ??
      vi.fn(async (_input: ArtifactStreamInput) => undefined),
    listApprovals: vi.fn(async (params) =>
      approvals
        .filter(
          (approval) =>
            (!params?.conversationId ||
              !approval.conversation_id ||
              approval.conversation_id === params.conversationId) &&
            (!params?.status || approval.status === params.status),
        )
        .map((approval) => ({ ...approval })),
    ),
    decideApproval: vi.fn(async (id, decision, reason) => {
      const approval = approvals.find((item) => item.id === id);
      if (!approval) throw new ApiError(404, "Approval was not found.");
      const updated: Approval = {
        ...approval,
        status: decision === "approve" ? "approved" : "denied",
        decided_at: new Date().toISOString(),
        decided_by_person_id: personId,
        decision_reason: reason ?? null,
      };
      approvals = approvals.map((item) => (item.id === id ? updated : item));
      return { ...updated };
    }),
    listRecentMemories: vi.fn(async (conversationId) =>
      (recent[conversationId] ?? []).map((record) => ({ ...record })),
    ),
    listArchivedMemories: vi.fn(async (conversationId) =>
      (archived[conversationId] ?? []).map((record) => ({ ...record })),
    ),
    searchMemories: vi.fn(async (query, conversationId, includeArchived = false) => {
      const pool = [
        ...Object.entries(recent)
          .filter(([key]) => !conversationId || key === conversationId)
          .flatMap(([, list]) => list),
        ...(includeArchived
          ? Object.entries(archived)
              .filter(([key]) => !conversationId || key === conversationId)
              .flatMap(([, list]) => list)
          : []),
      ];
      return pool
        .filter((record) => record.content.toLowerCase().includes(query.toLowerCase()))
        .map((record) => ({ ...record }));
    }),
    proposeMemory: vi.fn(async (input) => {
      const now = new Date().toISOString();
      const record = makeMemory(`mem-${++counter}`, input.conversation_id, {
        owner_person_id: personId,
        created_by_person_id: personId,
        updated_by_person_id: personId,
        content: input.content,
        memory_type: input.memory_type ?? "note",
        importance: input.importance ?? 1,
        confidence: input.confidence ?? 0.8,
        provenance: input.provenance ?? "stated",
        claim_status: input.provenance === "inferred" ? "inferred" : "stated",
        review_state: "proposed",
        state: "active",
        observed_at: now,
        created_at: now,
        updated_at: now,
      });
      recent[input.conversation_id] = [...(recent[input.conversation_id] ?? []), record];
      return { ...record };
    }),
    commitMemory: vi.fn(async (id) => {
      const found = findMemory(id);
      if (!found) throw new ApiError(404, "Memory record was not found.");
      found.record.review_state = "committed";
      found.record.reviewed_at = new Date().toISOString();
      found.record.updated_at = new Date().toISOString();
      return { ...found.record };
    }),
    correctMemory: vi.fn(async (id, input) => {
      const found = findMemory(id);
      if (!found) throw new ApiError(404, "Memory record was not found.");
      const updated: MemoryRecord = {
        ...found.record,
        ...(input.content !== undefined ? { content: input.content } : {}),
        ...(input.memory_type !== undefined ? { memory_type: input.memory_type } : {}),
        ...(input.importance !== undefined ? { importance: input.importance } : {}),
        ...(input.confidence !== undefined ? { confidence: input.confidence } : {}),
        ...(input.provenance !== undefined ? { provenance: input.provenance } : {}),
        ...(input.claim_status !== undefined ? { claim_status: input.claim_status } : {}),
        correction_reference: input.correction_reference ?? found.record.correction_reference,
        corrected_at: new Date().toISOString(),
        updated_by_person_id: personId,
        updated_at: new Date().toISOString(),
      };
      Object.assign(found.record, updated);
      return { ...found.record };
    }),
    disputeMemory: vi.fn(async (id, reason) => {
      const found = findMemory(id);
      if (!found) throw new ApiError(404, "Memory record was not found.");
      found.record.claim_status = "disputed";
      found.record.dispute_reason = reason;
      found.record.updated_at = new Date().toISOString();
      return { ...found.record };
    }),
    archiveMemory: vi.fn(async (id) => {
      const found = findMemory(id);
      if (!found) throw new ApiError(404, "Memory record was not found.");
      found.record.state = "archived";
      found.record.archived_at = new Date().toISOString();
      found.record.updated_at = new Date().toISOString();
      moveMemory(found.record, archived);
      return { ...found.record };
    }),
    restoreMemory: vi.fn(async (id) => {
      const found = findMemory(id);
      if (!found) throw new ApiError(404, "Memory record was not found.");
      found.record.state = "active";
      found.record.archived_at = null;
      found.record.updated_at = new Date().toISOString();
      moveMemory(found.record, recent);
      return { ...found.record };
    }),
    deleteMemory: vi.fn(async (id) => {
      for (const list of [...Object.values(recent), ...Object.values(archived)]) {
        const index = list.findIndex((item) => item.id === id);
        if (index >= 0) list.splice(index, 1);
      }
    }),
    exportMemories: vi.fn(async (conversationId, includeArchived = true) => {
      const records = [
        ...(recent[conversationId] ?? []),
        ...(includeArchived ? archived[conversationId] ?? [] : []),
      ].map((record) => ({ ...record }));
      return { conversation_id: conversationId, record_count: records.length, records };
    }),
    listArtifacts: vi.fn(async (conversationId) =>
      (artifactsByConversation[conversationId] ?? []).map((artifact) => ({ ...artifact })),
    ),
    getArtifact: vi.fn(async (id) => {
      const found = findArtifact(id);
      if (!found) throw new ApiError(404, "Artifact was not found.");
      return { ...found.artifact };
    }),
    deleteArtifact: vi.fn(async (id) => {
      for (const [conversationId, list] of Object.entries(artifactsByConversation)) {
        artifactsByConversation[conversationId] = list.filter((item) => item.id !== id);
      }
    }),
    retryArtifact: vi.fn(async (id) => {
      const found = findArtifact(id);
      if (!found) throw new ApiError(404, "Artifact was not found.");
      const updated = options.retryResult ? options.retryResult(found.artifact) : found.artifact;
      const index = found.list.findIndex((item) => item.id === id);
      if (index >= 0) found.list[index] = updated;
      return { ...updated };
    }),
    exportArtifact: vi.fn(async (id) => {
      const found = findArtifact(id);
      if (!found) throw new ApiError(404, "Artifact was not found.");
      return { ...found.artifact, exported_at: new Date().toISOString() };
    }),
    getArtifactImage: vi.fn(async () =>
      options.imageResult ?? { url: "blob:mock-image", mediaType: "image/png" },
    ),
  };
  return { api };
}
