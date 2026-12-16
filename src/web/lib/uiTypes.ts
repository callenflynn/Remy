import type { Approval, Artifact, Conversation, MemoryRecord } from "./types";

export type UIMessageStatus = "complete" | "streaming" | "failed" | "cancelled";

export interface UIMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: UIMessageStatus;
}

export interface SessionState {
  conversation: Conversation;
  messages: UIMessage[];
  loaded: boolean;
  loading: boolean;
  loadError: string | null;
  streaming: boolean;
  status: string;
  error: string | null;
  errorCode: string | null;
  tokenCount: number;
  tokensPerSecond: number | null;
  retryPrompt: string | null;
  approvals: Approval[];
  approvalsError: string | null;
  memories: MemoryRecord[];
  archivedMemories: MemoryRecord[];
  memoryLoaded: boolean;
  memoryError: string | null;
  artifacts: Artifact[];
  artifactsLoaded: boolean;
  artifactsError: string | null;
  draft: string;
}

export function newLocalConversation(ownerPersonId: string, title = "Public chat"): Conversation {
  const now = new Date().toISOString();
  const random =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return {
    id: `local-${random}`,
    owner_person_id: ownerPersonId,
    title,
    created_at: now,
    updated_at: now,
    archived_at: null,
  };
}

export function emptySession(
  conversation: Conversation,
  options?: { loaded?: boolean; local?: boolean },
): SessionState {
  const loaded = options?.loaded ?? false;
  return {
    conversation,
    messages: [],
    loaded,
    loading: false,
    loadError: null,
    streaming: false,
    status: "Idle",
    error: null,
    errorCode: null,
    tokenCount: 0,
    tokensPerSecond: null,
    retryPrompt: null,
    approvals: [],
    approvalsError: null,
    memories: [],
    archivedMemories: [],
    memoryLoaded: loaded,
    memoryError: null,
    artifacts: [],
    artifactsLoaded: loaded,
    artifactsError: null,
    draft: "",
  };
}
