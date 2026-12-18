"use client";

import {
  FormEvent,
  KeyboardEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { ApiError, apiBaseUrl, createApiClient } from "../lib/api";
import type {
  ApiClient,
  Approval,
  Artifact,
  ArtifactType,
  Conversation,
  MeResponse,
  MemoryRecord,
  MemoryUpdateInput,
  MessageRecord,
  PersonStatus,
  ProviderStatus,
  SSEEvent,
  SetupInput,
} from "../lib/types";
import {
  UIMessage,
  SessionState,
  emptySession,
  newLocalConversation,
} from "../lib/uiTypes";
import { ApprovalsPanel } from "./ApprovalsPanel";
import { ArtifactPanel } from "./ArtifactPanel";
import { Markdown } from "./Markdown";
import { MemoryPanel } from "./MemoryPanel";
import { SettingsPanel } from "./SettingsPanel";

type PanelTab = "artifacts" | "memory" | "approvals" | "settings";
type Theme = "dark" | "light";

function readStorage(key: string): string {
  try {
    if (typeof window === "undefined") return "";
    return window.localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function writeStorage(key: string, value: string) {
  try {
    if (typeof window === "undefined") return;
    if (value) window.localStorage.setItem(key, value);
    else window.localStorage.removeItem(key);
  } catch {
    // Storage can be unavailable in private or restricted contexts.
  }
}

function makeId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function safeMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

function hasMemoryRead(me: MeResponse | null): boolean {
  return Boolean(me?.person.capabilities.includes("memory:read"));
}

function hasMemoryWrite(me: MeResponse | null): boolean {
  return Boolean(me?.person.capabilities.includes("memory:write"));
}

function isAbort(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

function isApprovalLike(value: unknown): value is Approval {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.id === "string" &&
    typeof record.action === "string" &&
    typeof record.resource === "string" &&
    typeof record.status === "string"
  );
}

function normalizeApproval(raw: Approval): Approval {
  return {
    ...raw,
    parameters:
      raw.parameters && typeof raw.parameters === "object"
        ? (raw.parameters as Record<string, unknown>)
        : {},
    reason: typeof raw.reason === "string" ? raw.reason : "",
    created_at: typeof raw.created_at === "string" ? raw.created_at : "",
    expires_at: typeof raw.expires_at === "string" ? raw.expires_at : "",
    decided_at: raw.decided_at ?? null,
    decided_by_person_id: raw.decided_by_person_id ?? null,
    decision_reason: raw.decision_reason ?? null,
    consumed_at: raw.consumed_at ?? null,
  };
}

function isArtifactLike(value: unknown): value is Artifact {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.id === "string" &&
    typeof record.conversation_id === "string" &&
    typeof record.artifact_type === "string" &&
    typeof record.title === "string" &&
    typeof record.status === "string"
  );
}

function normalizeArtifact(raw: Artifact): Artifact {
  return {
    ...raw,
    source_message_id: raw.source_message_id ?? null,
    payload:
      raw.payload && typeof raw.payload === "object"
        ? (raw.payload as Record<string, unknown>)
        : {},
    provenance: typeof raw.provenance === "string" ? raw.provenance : "chat",
    error_code: raw.error_code ?? null,
    error_message: raw.error_message ?? null,
    provider: raw.provider ?? null,
    model: raw.model ?? null,
    alt_text: raw.alt_text ?? null,
    content_url: raw.content_url ?? null,
    created_at: typeof raw.created_at === "string" ? raw.created_at : "",
    updated_at: typeof raw.updated_at === "string" ? raw.updated_at : "",
  };
}

function isMemoryLike(value: unknown): value is MemoryRecord {
  if (!value || typeof value !== "object") return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.id === "string" &&
    typeof record.conversation_id === "string" &&
    typeof record.content === "string" &&
    typeof record.state === "string"
  );
}

function upsertById<T extends { id: string }>(items: T[], item: T): T[] {
  return items.some((existing) => existing.id === item.id)
    ? items.map((existing) => (existing.id === item.id ? item : existing))
    : [...items, item];
}

function upsertArtifact(items: Artifact[], artifact: Artifact): Artifact[] {
  return upsertById(items, artifact);
}

function applyMemoryRecord(session: SessionState, record: MemoryRecord): SessionState {
  const memories = session.memories.filter((item) => item.id !== record.id);
  const archived = session.archivedMemories.filter((item) => item.id !== record.id);
  if (record.state === "archived") {
    return { ...session, memories, archivedMemories: [...archived, record] };
  }
  if (record.state === "active") {
    return { ...session, memories: [...memories, record], archivedMemories: archived };
  }
  return { ...session, memories, archivedMemories: archived };
}

function placeholderArtifact(
  id: string,
  conversationId: string,
  data: Record<string, unknown>,
  status: "pending" | "failed" = "pending",
): Artifact {
  const now = new Date().toISOString();
  const rawType = typeof data.artifact_type === "string" ? data.artifact_type : "chart";
  const allowed: ArtifactType[] = ["chart", "table", "image", "code", "file", "text", "markdown"];
  const artifactType = (allowed as string[]).includes(rawType)
    ? (rawType as ArtifactType)
    : "chart";
  return {
    id,
    owner_person_id: "",
    conversation_id: conversationId,
    source_message_id: null,
    artifact_type: artifactType,
    title: typeof data.title === "string" && data.title ? data.title : "Artifact",
    payload: {},
    provenance: "chat",
    status,
    error_code:
      status === "failed"
        ? typeof data.error_code === "string"
          ? data.error_code
          : "artifact_failed"
        : null,
    error_message:
      status === "failed"
        ? typeof data.error_message === "string"
          ? data.error_message
          : "Artifact generation failed."
        : null,
    provider: null,
    model: null,
    alt_text: null,
    content_url: null,
    created_at: now,
    updated_at: now,
  };
}

function MessageView({ message, agentName }: { message: UIMessage; agentName: string }) {
  return (
    <article
      className={`message ${message.role} message-status-${message.status}`}
      data-testid={`message-${message.role}`}
    >
      <header className="message-head">
        <span className="message-role">{message.role === "user" ? "you" : agentName}</span>
        <span className="message-status">{message.status}</span>
      </header>
      {message.role === "assistant" ? (
        <Markdown content={message.content} />
      ) : (
        <p className="user-text">{message.content}</p>
      )}
    </article>
  );
}

export function RemyApp({ api }: { api?: ApiClient }) {
  const [client, setClient] = useState<ApiClient>(() => api ?? createApiClient());
  const [me, setMe] = useState<MeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [authRequired, setAuthRequired] = useState(false);
  const [setupRequired, setSetupRequired] = useState(false);
  const [authGateError, setAuthGateError] = useState<string | null>(null);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [setupSubmitting, setSetupSubmitting] = useState(false);
  const [setupModels, setSetupModels] = useState<string[]>([]);
  const [setupModelsLoading, setSetupModelsLoading] = useState(false);
  const [setupModelsError, setSetupModelsError] = useState<string | null>(null);
  const [appError, setAppError] = useState<string | null>(null);
  const [sessions, setSessions] = useState<Record<string, SessionState>>({});
  const sessionsRef = useRef(sessions);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const [panelTab, setPanelTab] = useState<PanelTab>("artifacts");
  const [conversationSearch, setConversationSearch] = useState("");
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [showArchived, setShowArchived] = useState(false);
  const [theme, setTheme] = useState<Theme>("dark");
  const [agentName, setAgentName] = useState("Remy");
  const [authUsername, setAuthUsername] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [setupForm, setSetupForm] = useState<SetupInput>({
    agent_name: "Remy",
    username: "",
    password: "",
    provider_api_key: "",
    provider_model: "",
    provider_base_url: "",
  });
  const [setupPasswordConfirmation, setSetupPasswordConfirmation] = useState("");
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  const mountedRef = useRef(true);
  const modelTypeaheadRef = useRef("");
  const modelTypeaheadTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const name = agentName.trim() || "Remy";
    document.title = `${name} — Personal agent workspace`;
  }, [agentName]);

  useEffect(() => {
    const storedTheme = readStorage("remy.theme");
    if (storedTheme === "light") setTheme("light");
    const storedAgentName = readStorage("remy.agentName");
    if (storedAgentName) setAgentName(storedAgentName);
  }, []);

  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  useEffect(() => {
    if (api) setClient(api);
  }, [api]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      controllersRef.current.forEach((controller) => controller.abort());
      controllersRef.current.clear();
    };
  }, []);

  const updateSession = useCallback(
    (sessionId: string, updater: (session: SessionState) => SessionState) => {
      setSessions((previous) => {
        const current = previous[sessionId];
        if (!current) return previous;
        const updated = updater(current);
        if (updated === current) return previous;
        return { ...previous, [sessionId]: updated };
      });
    },
    [],
  );

  const loadSessionData = useCallback(
    (sessionId: string, apiClient: ApiClient, includeMemory: boolean) => {
      updateSession(sessionId, (session) => ({
        ...session,
        loading: true,
        loadError: null,
      }));
      apiClient
        .listMessages(sessionId)
        .then((records: MessageRecord[]) => {
          if (!mountedRef.current) return;
          const messages: UIMessage[] = records
            .filter((record) => record.role === "user" || record.role === "assistant")
            .map((record) => ({
              id: record.id,
              role: record.role as "user" | "assistant",
              content: record.content,
              status: "complete" as const,
            }));
          updateSession(sessionId, (session) => ({
            ...session,
            loaded: true,
            loading: false,
            loadError: null,
            messages:
              session.streaming || session.messages.length > 0 ? session.messages : messages,
          }));
        })
        .catch((caught: unknown) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            loaded: true,
            loading: false,
            loadError: safeMessage(caught, "Messages could not be loaded."),
          }));
        });
      apiClient
        .listArtifacts(sessionId)
        .then((items: Artifact[]) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            artifacts: items,
            artifactsLoaded: true,
            artifactsError: null,
          }));
        })
        .catch((caught: unknown) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            artifactsLoaded: true,
            artifactsError: safeMessage(caught, "Artifacts could not be loaded."),
          }));
        });
      apiClient
        .listApprovals({ conversationId: sessionId })
        .then((items: Approval[]) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            approvals: items.map(normalizeApproval),
            approvalsError: null,
          }));
        })
        .catch((caught: unknown) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            approvalsError: safeMessage(caught, "Approvals could not be loaded."),
          }));
        });
      if (!includeMemory) {
        updateSession(sessionId, (session) => ({ ...session, memoryLoaded: true }));
        return;
      }
      apiClient
        .listRecentMemories(sessionId, true)
        .then((items: MemoryRecord[]) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            memories: items,
            memoryLoaded: true,
            memoryError: null,
          }));
        })
        .catch((caught: unknown) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            memoryLoaded: true,
            memoryError: safeMessage(caught, "Memory could not be loaded."),
          }));
        });
      apiClient
        .listArchivedMemories(sessionId, true)
        .then((items: MemoryRecord[]) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            archivedMemories: items,
            memoryLoaded: true,
          }));
        })
        .catch((caught: unknown) => {
          if (!mountedRef.current) return;
          updateSession(sessionId, (session) => ({
            ...session,
            memoryLoaded: true,
            memoryError: session.memoryError ?? safeMessage(caught, "Memory could not be loaded."),
          }));
        });
    },
    [updateSession],
  );

  const showLocalWorkspace = useCallback(
    (person: PersonStatus) => {
      const local = newLocalConversation(person.id);
      const session = emptySession(local, { loaded: true });
      setSessions({ [local.id]: session });
      setActiveId(local.id);
    },
    [],
  );

  const loadWorkspace = useCallback(
    async (apiClient: ApiClient) => {
      setLoading(true);
      setAppError(null);
      setAuthRequired(false);
      try {
        const status = await apiClient.getSetupStatus();
        if (!mountedRef.current) return;
        setSetupRequired(status.setup_required);
        if (status.agent_name.trim()) {
          setAgentName(status.agent_name);
          writeStorage("remy.agentName", status.agent_name);
        }
        if (status.setup_required) {
          setSetupForm((previous) => ({
            ...previous,
            agent_name: status.agent_name || previous.agent_name,
          }));
          return;
        }
        const meResponse = await apiClient.getMe();
        if (!mountedRef.current) return;
        setMe(meResponse);
        if (!meResponse.person.capabilities.includes("memory:read")) {
          showLocalWorkspace(meResponse.person);
          return;
        }
        let conversations: Conversation[];
        try {
          conversations = await apiClient.listConversations(true);
        } catch (caught) {
          if (caught instanceof ApiError && caught.status === 403) {
            showLocalWorkspace(meResponse.person);
            return;
          }
          throw caught;
        }
        if (!mountedRef.current) return;
        const initial: Record<string, SessionState> = {};
        for (const conversation of conversations) {
          initial[conversation.id] = emptySession(conversation);
        }
        setSessions(initial);
        const first =
          conversations.find((conversation) => !conversation.archived_at) ?? conversations[0];
        if (first) {
          setActiveId(first.id);
          void loadSessionData(first.id, apiClient, true);
        } else {
          setActiveId(null);
        }
      } catch (caught) {
        if (!mountedRef.current) return;
        if (caught instanceof ApiError && caught.status === 401) {
          setAuthRequired(true);
          setSessions({});
          setActiveId(null);
        } else {
          setAppError(safeMessage(caught, "The workspace could not be loaded."));
        }
      } finally {
        if (mountedRef.current) setLoading(false);
      }
    },
    [loadSessionData, showLocalWorkspace],
  );

  useEffect(() => {
    void loadWorkspace(client);
  }, [client, loadWorkspace]);

  function selectConversation(sessionId: string) {
    setActiveId(sessionId);
    setSidebarOpen(false);
    const session = sessionsRef.current[sessionId];
    if (session && !session.loaded && !session.loading && me) {
      void loadSessionData(sessionId, client, hasMemoryRead(me));
    }
  }

  async function handleNewConversation() {
    if (!me) return;
    setAppError(null);
    if (!hasMemoryRead(me)) {
      const count = Object.keys(sessionsRef.current).length + 1;
      const conversation = newLocalConversation(me.person.id, `Public chat ${count}`);
      const session = emptySession(conversation, { loaded: true });
      setSessions((previous) => ({ ...previous, [conversation.id]: session }));
      setActiveId(conversation.id);
      setSidebarOpen(false);
      setPanelOpen(false);
      return;
    }
    try {
      const conversation = await client.createConversation("New conversation");
      const session = emptySession(conversation, { loaded: true });
      setSessions((previous) => ({ ...previous, [conversation.id]: session }));
      setActiveId(conversation.id);
      setSidebarOpen(false);
    } catch (caught) {
      setAppError(safeMessage(caught, "A new conversation could not be created."));
    }
  }

  function beginRename(session: SessionState) {
    setRenamingId(session.conversation.id);
    setRenameValue(session.conversation.title);
  }

  async function saveRename(event: FormEvent<HTMLFormElement>, sessionId: string) {
    event.preventDefault();
    const title = renameValue.trim();
    if (!title) return;
    setAppError(null);
    const isLocal = sessionId.startsWith("local-");
    try {
      if (isLocal) {
        updateSession(sessionId, (session) => ({
          ...session,
          conversation: { ...session.conversation, title, updated_at: new Date().toISOString() },
        }));
      } else {
        const updated = await client.renameConversation(sessionId, title);
        updateSession(sessionId, (session) => ({
          ...session,
          conversation: { ...session.conversation, ...updated },
        }));
      }
      setRenamingId(null);
      setRenameValue("");
    } catch (caught) {
      setAppError(safeMessage(caught, "The conversation could not be renamed."));
    }
  }

  function pickNextActive(excludeId: string, remaining: Record<string, SessionState>): string | null {
    const candidates = Object.values(remaining).filter(
      (session) => session.conversation.id !== excludeId && !session.conversation.archived_at,
    );
    return candidates.length > 0 ? candidates[0].conversation.id : null;
  }

  async function archiveConversation(sessionId: string) {
    setAppError(null);
    const isLocal = sessionId.startsWith("local-");
    try {
      if (isLocal) {
        updateSession(sessionId, (session) => ({
          ...session,
          conversation: {
            ...session.conversation,
            archived_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
        }));
      } else {
        const updated = await client.archiveConversation(sessionId);
        updateSession(sessionId, (session) => ({
          ...session,
          conversation: { ...session.conversation, ...updated },
        }));
      }
      if (activeId === sessionId && !showArchived) {
        const next = pickNextActive(sessionId, sessionsRef.current);
        setActiveId(next);
      }
    } catch (caught) {
      setAppError(safeMessage(caught, "The conversation could not be archived."));
    }
  }

  async function restoreConversation(sessionId: string) {
    setAppError(null);
    const isLocal = sessionId.startsWith("local-");
    try {
      if (isLocal) {
        updateSession(sessionId, (session) => ({
          ...session,
          conversation: {
            ...session.conversation,
            archived_at: null,
            updated_at: new Date().toISOString(),
          },
        }));
      } else {
        const updated = await client.restoreConversation(sessionId);
        updateSession(sessionId, (session) => ({
          ...session,
          conversation: { ...session.conversation, ...updated },
        }));
      }
    } catch (caught) {
      setAppError(safeMessage(caught, "The conversation could not be restored."));
    }
  }

  async function deleteConversation(sessionId: string) {
    setAppError(null);
    const isLocal = sessionId.startsWith("local-");
    const controller = controllersRef.current.get(sessionId);
    if (controller) {
      controller.abort();
      controllersRef.current.delete(sessionId);
    }
    try {
      if (!isLocal) await client.deleteConversation(sessionId);
      setSessions((previous) => {
        const remaining = { ...previous };
        delete remaining[sessionId];
        if (activeId === sessionId) {
          const next = Object.values(remaining).find(
            (session) => !session.conversation.archived_at || showArchived,
          );
          setActiveId(next ? next.conversation.id : null);
        }
        return remaining;
      });
    } catch (caught) {
      setAppError(safeMessage(caught, "The conversation could not be deleted."));
    }
  }

  async function startGeneration(sessionId: string, promptText: string, isRetry: boolean) {
    const current = sessionsRef.current[sessionId];
    if (!current || current.streaming || !promptText.trim()) return;
    const persistent = hasMemoryRead(me);
    const conversationId = persistent ? current.conversation.id : null;
    const apiClient = client;
    let baseMessages = current.messages;
    if (isRetry) {
      baseMessages = [...current.messages];
      while (
        baseMessages.length > 0 &&
        baseMessages[baseMessages.length - 1].role === "assistant" &&
        baseMessages[baseMessages.length - 1].status !== "complete"
      ) {
        baseMessages.pop();
      }
      if (!baseMessages.some((message) => message.role === "user")) {
        updateSession(sessionId, (session) => ({
          ...session,
          error: "There is no message to retry.",
          errorCode: "retry_unavailable",
          status: "Failed",
        }));
        return;
      }
    } else {
      if (persistent) {
        try {
          await apiClient.appendMessage(current.conversation.id, {
            role: "user",
            content: promptText.trim(),
          });
        } catch (caught) {
          updateSession(sessionId, (session) => ({
            ...session,
            error: safeMessage(caught, "The message could not be saved."),
            errorCode: "message_not_saved",
            status: "Failed",
          }));
          return;
        }
      }
      baseMessages = [
        ...current.messages,
        {
          id: makeId(),
          role: "user" as const,
          content: promptText.trim(),
          status: "complete" as const,
        },
      ];
    }

    const requestId = makeId();
    const controller = new AbortController();
    controllersRef.current.set(sessionId, controller);
    const startedAt = Date.now();
    let tokenCount = 0;
    let assistantId: string | null = null;
    let assistantText = "";
    let terminalError = false;
    let terminalDone = false;

    updateSession(sessionId, (session) => ({
      ...session,
      messages: baseMessages,
      streaming: true,
      status: "Connecting",
      error: null,
      errorCode: null,
      tokenCount: 0,
      tokensPerSecond: null,
      retryPrompt: promptText.trim(),
      draft: isRetry ? session.draft : "",
    }));

    const chatInput = baseMessages
      .filter((message): message is UIMessage & { role: "user" | "assistant" } =>
        message.role === "user" || message.role === "assistant",
      )
      .map((message) => ({ role: message.role, content: message.content }));

    const matchesScope = (data: Record<string, unknown>): boolean => {
      if (me && typeof data.person_id === "string" && data.person_id !== me.person.id) {
        return false;
      }
      if (typeof data.conversation_id === "string") {
        if (!conversationId || data.conversation_id !== conversationId) return false;
      }
      return true;
    };

    const upsertApprovalForSession = (raw: unknown) => {
      if (!isApprovalLike(raw)) return null;
      if (
        typeof raw.conversation_id === "string" &&
        raw.conversation_id !== conversationId
      ) {
        return null;
      }
      const approval = normalizeApproval(raw);
      updateSession(sessionId, (session) => ({
        ...session,
        approvals: upsertById(session.approvals, approval),
      }));
      return approval;
    };

    const upsertMemoryForSession = (raw: unknown) => {
      if (!isMemoryLike(raw)) return null;
      if (!conversationId || raw.conversation_id !== conversationId) return null;
      const record = raw as MemoryRecord;
      updateSession(sessionId, (session) => applyMemoryRecord(session, record));
      return record;
    };

    const upsertArtifactForSession = (artifact: Artifact) => {
      if (!conversationId || artifact.conversation_id !== conversationId) return;
      updateSession(sessionId, (session) => ({
        ...session,
        artifacts: upsertArtifact(session.artifacts, artifact),
        artifactsLoaded: true,
      }));
    };

    const onEvent = (event: SSEEvent) => {
      if (controller.signal.aborted) return;
      const data = event.data ?? {};
      if (!matchesScope(data)) return;
      switch (event.event) {
        case "ready": {
          updateSession(sessionId, (session) => ({
            ...session,
            status: session.tokenCount > 0 ? session.status : "Streaming",
          }));
          break;
        }
        case "token": {
          const text = typeof data.text === "string" ? data.text : "";
          if (!text) return;
          tokenCount += 1;
          assistantText += text;
          const elapsedMs = Date.now() - startedAt;
          const rate = elapsedMs > 0 ? tokenCount / (elapsedMs / 1000) : null;
          if (assistantId === null) assistantId = makeId();
          const currentAssistantId = assistantId;
          updateSession(sessionId, (session) => {
            const exists = session.messages.some((message) => message.id === currentAssistantId);
            const messages: UIMessage[] = exists
              ? session.messages.map((message) =>
                  message.id === currentAssistantId
                    ? { ...message, content: assistantText, status: "streaming" as const }
                    : message,
                )
              : [
                  ...session.messages,
                  {
                    id: currentAssistantId,
                    role: "assistant" as const,
                    content: assistantText,
                    status: "streaming" as const,
                  },
                ];
            return {
              ...session,
              messages,
              tokenCount,
              tokensPerSecond: rate,
              status: "Streaming",
            };
          });
          break;
        }
        case "status": {
          const label =
            typeof data.message === "string"
              ? data.message
              : typeof data.status === "string"
                ? data.status
                : "Working";
          updateSession(sessionId, (session) => ({ ...session, status: label }));
          break;
        }
        case "tool_started": {
          const name = String(data.tool ?? data.name ?? "tool");
          updateSession(sessionId, (session) => ({
            ...session,
            status: `Running ${name}`,
          }));
          break;
        }
        case "tool_completed": {
          const name = String(data.tool ?? data.name ?? "tool");
          updateSession(sessionId, (session) => ({
            ...session,
            status: `Completed ${name}`,
          }));
          break;
        }
        case "approval_required": {
          const approval = upsertApprovalForSession(data.approval ?? data);
          updateSession(sessionId, (session) => ({
            ...session,
            status: approval ? `Approval required: ${approval.action}` : "Approval required",
          }));
          break;
        }
        case "memory_proposed": {
          const record = upsertMemoryForSession(data.record ?? data.memory ?? data);
          updateSession(sessionId, (session) => ({
            ...session,
            status: record ? "Memory proposed" : session.status,
          }));
          break;
        }
        case "artifact_started": {
          const parsed = isArtifactLike(data.artifact) ? normalizeArtifact(data.artifact) : null;
          if (parsed) upsertArtifactForSession(parsed);
          else if (conversationId && typeof data.artifact_id === "string") {
            upsertArtifactForSession(placeholderArtifact(data.artifact_id, conversationId, data));
          }
          updateSession(sessionId, (session) => ({ ...session, status: "Artifact started" }));
          break;
        }
        case "artifact_progress": {
          const stage = typeof data.stage === "string" ? data.stage : "working";
          updateSession(sessionId, (session) => ({
            ...session,
            status: `Artifact ${stage}`,
          }));
          break;
        }
        case "artifact_chart": {
          const parsed = isArtifactLike(data.artifact) ? normalizeArtifact(data.artifact) : null;
          if (parsed) {
            upsertArtifactForSession(parsed);
          } else if (
            conversationId &&
            typeof data.artifact_id === "string" &&
            data.chart &&
            typeof data.chart === "object"
          ) {
            const chart = data.chart as Record<string, unknown>;
            const placeholder = placeholderArtifact(
              data.artifact_id,
              conversationId,
              { ...data, artifact_type: "chart" },
              "pending",
            );
            upsertArtifactForSession({
              ...placeholder,
              payload: chart,
              status: "ready",
              title:
                typeof chart.title === "string" && chart.title ? chart.title : placeholder.title,
            });
          }
          updateSession(sessionId, (session) => ({ ...session, status: "Chart ready" }));
          break;
        }
        case "artifact_image": {
          const parsed = isArtifactLike(data.artifact) ? normalizeArtifact(data.artifact) : null;
          if (parsed) {
            upsertArtifactForSession(parsed);
            updateSession(sessionId, (session) => ({
              ...session,
              status: parsed.status === "ready" ? "Image ready" : "Image artifact updated",
            }));
          }
          break;
        }
        case "artifact_completed": {
          const parsed = isArtifactLike(data.artifact) ? normalizeArtifact(data.artifact) : null;
          if (parsed) upsertArtifactForSession(parsed);
          updateSession(sessionId, (session) => ({ ...session, status: "Artifact ready" }));
          setPanelOpen(true);
          setPanelTab("artifacts");
          break;
        }
        case "artifact_failed": {
          const parsed = isArtifactLike(data.artifact) ? normalizeArtifact(data.artifact) : null;
          if (parsed) upsertArtifactForSession(parsed);
          else if (conversationId && typeof data.artifact_id === "string") {
            upsertArtifactForSession(
              placeholderArtifact(data.artifact_id, conversationId, data, "failed"),
            );
          }
          updateSession(sessionId, (session) => ({ ...session, status: "Artifact failed" }));
          setPanelOpen(true);
          setPanelTab("artifacts");
          break;
        }
        case "error": {
          terminalError = true;
          const code = typeof data.code === "string" ? data.code : "provider_error";
          const message =
            typeof data.message === "string" ? data.message : "The request failed.";
          const failedAssistantId = assistantId;
          updateSession(sessionId, (session) => ({
            ...session,
            streaming: false,
            status: "Failed",
            error: message,
            errorCode: code,
            tokensPerSecond: session.tokensPerSecond,
            messages: failedAssistantId
              ? session.messages.map((item) =>
                  item.id === failedAssistantId
                    ? { ...item, status: "failed" as const }
                    : item,
                )
              : session.messages,
          }));
          break;
        }
        case "done": {
          terminalDone = true;
          const completedAssistantId = assistantId;
          updateSession(sessionId, (session) => ({
            ...session,
            streaming: false,
            status: "Complete",
            tokensPerSecond: session.tokensPerSecond,
            messages: completedAssistantId
              ? session.messages.map((item) =>
                  item.id === completedAssistantId
                    ? { ...item, status: "complete" as const }
                    : item,
                )
              : session.messages,
          }));
          break;
        }
        default:
          break;
      }
    };

    try {
      await apiClient.streamChat({
        conversationId,
        requestId,
        messages: chatInput,
        signal: controller.signal,
        onEvent,
      });
      if (!terminalError && !terminalDone && !controller.signal.aborted) {
        const incompleteAssistantId = assistantId;
        updateSession(sessionId, (session) => ({
          ...session,
          streaming: false,
          status: "Failed",
          error: "The stream ended before completion.",
          errorCode: "stream_incomplete",
          messages: incompleteAssistantId
            ? session.messages.map((item) =>
                item.id === incompleteAssistantId
                  ? { ...item, status: "failed" as const }
                  : item,
              )
            : session.messages,
        }));
      }
    } catch (caught) {
      if (controller.signal.aborted || isAbort(caught)) {
        updateSession(sessionId, (session) => ({
          ...session,
          streaming: false,
          status: "Stopped",
          messages: session.messages.map((message) =>
            message.status === "streaming"
              ? { ...message, status: "cancelled" as const }
              : message,
          ),
        }));
      } else {
        updateSession(sessionId, (session) => ({
          ...session,
          streaming: false,
          status: "Failed",
          error: safeMessage(caught, "The request failed."),
          errorCode: "request_failed",
          messages: session.messages.map((message) =>
            message.status === "streaming"
              ? { ...message, status: "failed" as const }
              : message,
          ),
        }));
      }
    } finally {
      if (controllersRef.current.get(sessionId) === controller) {
        controllersRef.current.delete(sessionId);
      }
      updateSession(sessionId, (session) =>
        session.streaming ? { ...session, streaming: false } : session,
      );
    }

    if (
      terminalDone &&
      !controller.signal.aborted &&
      assistantText.trim() &&
      persistent &&
      conversationId
    ) {
      try {
        await apiClient.appendMessage(conversationId, {
          role: "assistant",
          content: assistantText,
        });
      } catch (caught) {
        updateSession(sessionId, (session) => ({
          ...session,
          error: session.error ?? safeMessage(caught, "The assistant reply could not be saved."),
          errorCode: session.errorCode ?? "reply_not_saved",
        }));
      }
    }
  }

  function cancelGeneration(sessionId: string) {
    const controller = controllersRef.current.get(sessionId);
    if (controller) {
      controller.abort();
      controllersRef.current.delete(sessionId);
    }
    updateSession(sessionId, (session) => ({
      ...session,
      streaming: false,
      status: "Stopped",
      messages: session.messages.map((message) =>
        message.status === "streaming"
          ? { ...message, status: "cancelled" as const }
          : message,
      ),
    }));
  }

  function sendActiveDraft() {
    if (!activeSession || activeSession.streaming) return;
    const text = activeSession.draft.trim();
    if (!text) return;
    void startGeneration(activeSession.conversation.id, text, false);
  }

  function handleSend(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    sendActiveDraft();
  }

  function handleComposerKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      sendActiveDraft();
    }
  }

  function handleAgentNameChange(value: string) {
    setAgentName(value);
    writeStorage("remy.agentName", value);
  }

  function handleThemeChange(nextTheme: Theme) {
    setTheme(nextTheme);
    writeStorage("remy.theme", nextTheme);
  }

  async function handleAuthGateSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!authUsername.trim() || !authPassword) return;
    setAuthGateError(null);
    try {
      await client.login(authUsername.trim(), authPassword);
      setAuthPassword("");
      setAuthRequired(false);
      await loadWorkspace(client);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) {
        setAuthGateError("Invalid username or password.");
      } else {
        setAuthGateError(safeMessage(caught, "Sign in failed."));
      }
    }
  }

  async function handleSetupSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!setupForm.agent_name.trim()) {
      setSetupError("Enter an agent name.");
      return;
    }
    if (setupForm.username.trim().length < 2) {
      setSetupError("Username must be at least 2 characters.");
      return;
    }
    if (setupForm.password.length < 12) {
      setSetupError("Password must be at least 12 characters.");
      return;
    }
    if (setupForm.password !== setupPasswordConfirmation) {
      setSetupError("Password confirmation does not match.");
      return;
    }
    setSetupSubmitting(true);
    setSetupError(null);
    try {
      await client.completeSetup(setupForm);
      handleAgentNameChange(setupForm.agent_name.trim());
      setSetupRequired(false);
      setSetupPasswordConfirmation("");
      await loadWorkspace(client);
    } catch (caught) {
      setSetupError(safeMessage(caught, "Setup could not be completed."));
    } finally {
      if (mountedRef.current) setSetupSubmitting(false);
    }
  }

  async function handleDiscoverModels() {
    if (!setupForm.provider_base_url.trim() && !setupForm.provider_api_key.trim()) {
      setSetupModelsError("Enter a provider endpoint or API key first.");
      return;
    }
    setSetupModelsLoading(true);
    setSetupModelsError(null);
    try {
      const models = await client.discoverModels({
        provider_api_key: setupForm.provider_api_key,
        provider_base_url: setupForm.provider_base_url,
      });
      setSetupModels(models);
      if (models.length > 0 && !setupForm.provider_model.trim()) {
        setSetupForm((previous) => ({ ...previous, provider_model: models[0] }));
      }
      if (models.length === 0) setSetupModelsError("The provider returned no models. You can enter a custom model.");
    } catch (caught) {
      setSetupModelsError(safeMessage(caught, "Models could not be loaded. You can enter a custom model."));
    } finally {
      if (mountedRef.current) setSetupModelsLoading(false);
    }
  }

  function handleSetupModelKeyDown(event: KeyboardEvent<HTMLSelectElement>) {
    if (event.key.length !== 1 || event.altKey || event.ctrlKey || event.metaKey) return;

    const typed = `${modelTypeaheadRef.current}${event.key}`.toLocaleLowerCase();
    const match = setupModels.find((model) => model.toLocaleLowerCase().startsWith(typed));
    const fallbackMatch = match
      ? null
      : setupModels.find((model) => model.toLocaleLowerCase().startsWith(event.key.toLocaleLowerCase()));
    const selected = match ?? fallbackMatch;

    event.preventDefault();
    modelTypeaheadRef.current = selected
      ? (match ? typed : event.key.toLocaleLowerCase())
      : "";
    if (modelTypeaheadTimerRef.current) clearTimeout(modelTypeaheadTimerRef.current);
    modelTypeaheadTimerRef.current = setTimeout(() => {
      modelTypeaheadRef.current = "";
      modelTypeaheadTimerRef.current = null;
    }, 800);

    if (selected) {
      setSetupForm((previous) => ({ ...previous, provider_model: selected }));
    }
  }

  async function handleSignOut() {
    setAppError(null);
    try {
      await client.logout();
    } catch {
      // The local session is cleared even if the server is unavailable.
    }
    setMe(null);
    setSessions({});
    setActiveId(null);
    setAuthRequired(true);
  }

  const activeSession = activeId ? sessions[activeId] ?? null : null;
  const displayName = agentName.trim() || "Remy";
  const memoryAvailable = hasMemoryRead(me);
  const memoryWritable = hasMemoryWrite(me);
  const providers: ProviderStatus = me?.providers ?? {
    chat: { configured: false, provider: null, model: null },
    images: { configured: false, provider: null, model: null },
    connectors: {},
  };

  const visibleSessions = useMemo(() => {
    const query = conversationSearch.trim().toLowerCase();
    return Object.values(sessions)
      .filter((session) => showArchived || !session.conversation.archived_at)
      .filter(
        (session) =>
          !query || session.conversation.title.toLowerCase().includes(query),
      );
  }, [sessions, showArchived, conversationSearch]);

  if (setupRequired) {
    return (
      <div className="auth-gate">
        <div className="auth-gate-artwork" aria-hidden="true">
          <div className="statue-wrapper">
            <img src="/nous-girl-black.svg" alt="" className="statue" />
          </div>
        </div>
        <form className="auth-gate-card" onSubmit={handleSetupSubmit}>
          <p className="eyebrow">First launch</p>
          <h1>Set up your agent</h1>
          <p className="muted">Choose the name and login for this local workspace.</p>
          <label className="field-label" htmlFor="setup-agent-name">Agent name</label>
          <input id="setup-agent-name" value={setupForm.agent_name} onChange={(event) => setSetupForm({ ...setupForm, agent_name: event.target.value })} required />
          <label className="field-label" htmlFor="setup-username">Username</label>
          <input id="setup-username" autoComplete="username" value={setupForm.username} onChange={(event) => setSetupForm({ ...setupForm, username: event.target.value })} required />
          <label className="field-label" htmlFor="setup-password">Password</label>
          <input id="setup-password" autoComplete="new-password" type="password" value={setupForm.password} onChange={(event) => setSetupForm({ ...setupForm, password: event.target.value })} required />
          <label className="field-label" htmlFor="setup-password-confirmation">Confirm password</label>
          <input id="setup-password-confirmation" autoComplete="new-password" type="password" value={setupPasswordConfirmation} onChange={(event) => setSetupPasswordConfirmation(event.target.value)} required />
          <p className="muted setup-help">Provider fields are optional. Use a custom OpenAI-compatible endpoint or configure one later.</p>
          <label className="field-label" htmlFor="setup-provider-key">Provider API key</label>
          <input id="setup-provider-key" type="password" value={setupForm.provider_api_key} onChange={(event) => setSetupForm({ ...setupForm, provider_api_key: event.target.value })} />
          <label className="field-label" htmlFor="setup-provider-url">Custom provider endpoint</label>
          <input id="setup-provider-url" type="url" placeholder="https://provider.example/v1" value={setupForm.provider_base_url} onChange={(event) => setSetupForm({ ...setupForm, provider_base_url: event.target.value })} />
          <button className="secondary-button" disabled={setupModelsLoading} type="button" onClick={() => void handleDiscoverModels()}>
            {setupModelsLoading ? "Detecting models…" : "Detect available models"}
          </button>
          {setupModels.length > 0 ? (
            <label className="field-label" htmlFor="setup-provider-model-select">
              Detected models
              <select id="setup-provider-model-select" value={setupModels.includes(setupForm.provider_model) ? setupForm.provider_model : "__custom__"} onKeyDown={handleSetupModelKeyDown} onChange={(event) => event.target.value !== "__custom__" && setSetupForm({ ...setupForm, provider_model: event.target.value })}>
                {setupModels.map((model) => <option key={model} value={model}>{model}</option>)}
                <option value="__custom__">Use a custom model below</option>
              </select>
            </label>
          ) : null}
          <label className="field-label" htmlFor="setup-provider-model">Provider model (custom or detected)</label>
          <input id="setup-provider-model" placeholder="e.g. gpt-4o-mini" value={setupForm.provider_model} onChange={(event) => setSetupForm({ ...setupForm, provider_model: event.target.value })} />
          <p className="muted setup-help">Model detection is optional. If it fails, enter a model name manually or start without provider settings.</p>
          {setupModelsError ? <div className="panel-error" role="alert">{setupModelsError}</div> : null}
          {setupError ? <div className="panel-error" role="alert">{setupError}</div> : null}
          <button className="primary-button" disabled={setupSubmitting} type="submit">{setupSubmitting ? "Setting up…" : "Start using the agent"}</button>
        </form>
      </div>
    );
  }

  if (!loading && !me && appError && !authRequired) {
    return (
      <div className="auth-gate auth-gate-simple">
        <div className="auth-gate-artwork" aria-hidden="true">
          <div className="statue-wrapper">
            <img src="/nous-girl-black.svg" alt="" className="statue" />
          </div>
        </div>
        <div className="auth-gate-card">
          <p className="eyebrow">Remy</p>
          <h1>Remy could not connect</h1>
          <p className="muted">Start the API with <code>./run.sh</code>, then try again.</p>
          <p className="muted">API URL: <code>{apiBaseUrl()}</code></p>
          <div className="panel-error" role="alert">{appError}</div>
          <button className="primary-button" type="button" onClick={() => void loadWorkspace(client)}>
            Try again
          </button>
        </div>
      </div>
    );
  }

  if (authRequired) {
    return (
      <div className="auth-gate">
        <div className="auth-gate-artwork" aria-hidden="true">
          <div className="statue-wrapper">
            <img src="/nous-girl-black.svg" alt="" className="statue" />
          </div>
        </div>
        <form className="auth-gate-card" onSubmit={handleAuthGateSubmit}>
          <p className="eyebrow">Remy</p>
          <h1>Sign in to your workspace</h1>
          <p className="muted">
            Use your Remy username and password. Your session is kept in an HttpOnly cookie.
          </p>
          <label className="field-label" htmlFor="auth-username">
            Username
          </label>
          <input
            aria-label="Username"
            autoComplete="username"
            id="auth-username"
            onChange={(event) => setAuthUsername(event.target.value)}
            type="text"
            value={authUsername}
          />
          <label className="field-label" htmlFor="auth-password">
            Password
          </label>
          <input
            aria-label="Password"
            autoComplete="current-password"
            id="auth-password"
            onChange={(event) => setAuthPassword(event.target.value)}
            type="password"
            value={authPassword}
          />
          {authGateError ? (
            <div className="panel-error" role="alert">
              {authGateError}
            </div>
          ) : null}
          <button
            className="primary-button"
            disabled={!authUsername.trim() || !authPassword}
            type="submit"
          >
            Sign in
          </button>
        </form>
      </div>
    );
  }

  function renderPanel(session: SessionState | null) {
    if (!session) {
      if (panelTab === "settings" && me) {
        return (
          <SettingsPanel
            activeSession={null}
            agentName={agentName}
            authNotice={appError}
            memoryAvailable={memoryAvailable}
            onAgentNameChange={handleAgentNameChange}
            onShowArchivedChange={setShowArchived}
            onSignOut={handleSignOut}
            onThemeChange={handleThemeChange}
            person={me.person}
            providers={providers}
            showArchived={showArchived}
            theme={theme}
          />
        );
      }
      return (
        <div className="panel-section">
          <p className="panel-empty">Start a conversation to see context panels.</p>
        </div>
      );
    }
    const sessionId = session.conversation.id;
    const sessionKey = sessionId;
    if (panelTab === "artifacts") {
      return (
        <ArtifactPanel
          actions={{
            refresh: async () => {
              const items = await client.listArtifacts(sessionId);
              updateSession(sessionId, (current) => ({
                ...current,
                artifacts: items,
                artifactsLoaded: true,
                artifactsError: null,
              }));
            },
            remove: async (id) => {
              await client.deleteArtifact(id);
              updateSession(sessionId, (current) => ({
                ...current,
                artifacts: current.artifacts.filter((item) => item.id !== id),
              }));
            },
            retry: async (id) => {
              const updated = await client.retryArtifact(id);
              updateSession(sessionId, (current) => ({
                ...current,
                artifacts: upsertArtifact(current.artifacts, updated),
              }));
              return updated;
            },
            export: async (id) => client.exportArtifact(id),
          }}
          api={client}
          artifacts={session.artifacts}
          canWrite={memoryWritable}
          error={session.artifactsError}
          key={`artifacts-${sessionKey}`}
          loaded={session.artifactsLoaded}
        />
      );
    }
    if (panelTab === "memory") {
      return (
        <MemoryPanel
          actions={{
            propose: async (input) => {
              const record = await client.proposeMemory({
                ...input,
                conversation_id: sessionId,
              });
              updateSession(sessionId, (current) => applyMemoryRecord(current, record));
              return record;
            },
            commit: async (id) => {
              const record = await client.commitMemory(id);
              updateSession(sessionId, (current) => applyMemoryRecord(current, record));
              return record;
            },
            correct: async (id, input: MemoryUpdateInput) => {
              const record = await client.correctMemory(id, input);
              updateSession(sessionId, (current) => applyMemoryRecord(current, record));
              return record;
            },
            dispute: async (id, reason) => {
              const record = await client.disputeMemory(id, reason);
              updateSession(sessionId, (current) => applyMemoryRecord(current, record));
              return record;
            },
            archive: async (id) => {
              const record = await client.archiveMemory(id);
              updateSession(sessionId, (current) => applyMemoryRecord(current, record));
              return record;
            },
            restore: async (id) => {
              const record = await client.restoreMemory(id);
              updateSession(sessionId, (current) => applyMemoryRecord(current, record));
              return record;
            },
            remove: async (id) => {
              await client.deleteMemory(id);
              updateSession(sessionId, (current) => ({
                ...current,
                memories: current.memories.filter((item) => item.id !== id),
                archivedMemories: current.archivedMemories.filter((item) => item.id !== id),
              }));
            },
            search: (query, includeArchived) =>
              client.searchMemories(query, sessionId, includeArchived),
          }}
          archived={session.archivedMemories}
          canRead={memoryAvailable}
          canWrite={memoryWritable}
          error={session.memoryError}
          key={`memory-${sessionKey}`}
          loaded={session.memoryLoaded}
          localMode={!memoryAvailable}
          records={session.memories}
        />
      );
    }
    if (panelTab === "approvals") {
      return (
        <ApprovalsPanel
          approvals={session.approvals}
          error={session.approvalsError}
          key={`approvals-${sessionKey}`}
          loading={session.loading && !session.loaded}
          onDecide={async (approval, decision) => {
            const updated = await client.decideApproval(approval.id, decision);
            updateSession(sessionId, (current) => ({
              ...current,
              approvals: upsertById(current.approvals, normalizeApproval(updated)),
            }));
          }}
          onRefresh={async () => {
            try {
              const items = await client.listApprovals({ conversationId: sessionId });
              updateSession(sessionId, (current) => ({
                ...current,
                approvals: items.map(normalizeApproval),
                approvalsError: null,
              }));
            } catch (caught) {
              updateSession(sessionId, (current) => ({
                ...current,
                approvalsError: safeMessage(caught, "Approvals could not be loaded."),
              }));
              throw caught;
            }
          }}
          person={me?.person ?? {
            id: "",
            subject_id: "",
            trust_rank: 2,
            is_owner: false,
            capabilities: [],
            is_delegated: false,
          }}
        />
      );
    }
    if (me) {
      return (
        <SettingsPanel
          activeSession={session}
          agentName={agentName}
          authNotice={appError}
          memoryAvailable={memoryAvailable}
          onAgentNameChange={handleAgentNameChange}
          onShowArchivedChange={setShowArchived}
          onSignOut={handleSignOut}
          onThemeChange={handleThemeChange}
          person={me.person}
          providers={providers}
          showArchived={showArchived}
          theme={theme}
        />
      );
    }
    return null;
  }

  return (
    <div className={`app-frame ${panelOpen ? "panel-open" : ""}`} data-theme={theme}>
      <aside
        aria-label="Conversations"
        className={`sidebar ${sidebarOpen ? "open" : ""}`}
        data-open={sidebarOpen}
      >
        <div className="brand-row">
          <span className="brand">REMY</span>
          <button
            aria-label="Close conversations"
            className="icon-button mobile-close"
            onClick={() => setSidebarOpen(false)}
            type="button"
          >
            ×
          </button>
        </div>
        <button
          className="new-conversation-button"
          onClick={() => void handleNewConversation()}
          type="button"
        >
          + New conversation
        </button>
        <input
          aria-label="Search conversations"
          className="search-input"
          onChange={(event) => setConversationSearch(event.target.value)}
          placeholder="Search conversations"
          value={conversationSearch}
        />
        <label className="checkbox-row sidebar-checkbox">
          <input
            checked={showArchived}
            onChange={(event) => setShowArchived(event.target.checked)}
            type="checkbox"
          />
          Show archived
        </label>
        <nav aria-label="Conversation history" className="conversation-list">
          {visibleSessions.length === 0 ? (
            <p className="muted sidebar-empty">
              {conversationSearch.trim() ? "No matching conversations." : "No conversations yet."}
            </p>
          ) : (
            <ul>
              {visibleSessions.map((session) => {
                const archived = Boolean(session.conversation.archived_at);
                const title = session.conversation.title;
                return (
                  <li
                    className={`conversation-item ${
                      session.conversation.id === activeId ? "active" : ""
                    }`}
                    key={session.conversation.id}
                  >
                    {renamingId === session.conversation.id ? (
                      <form
                        className="rename-form"
                        onSubmit={(event) => void saveRename(event, session.conversation.id)}
                      >
                        <input
                          aria-label="Conversation title"
                          onChange={(event) => setRenameValue(event.target.value)}
                          value={renameValue}
                        />
                        <button className="mini-button" type="submit">
                          Save
                        </button>
                        <button
                          className="mini-button"
                          onClick={() => setRenamingId(null)}
                          type="button"
                        >
                          Cancel
                        </button>
                      </form>
                    ) : (
                      <>
                        <button
                          aria-current={
                            session.conversation.id === activeId ? "true" : undefined
                          }
                          aria-label={title}
                          className="conversation-select"
                          onClick={() => selectConversation(session.conversation.id)}
                          type="button"
                        >
                          <span className="conversation-title">{title}</span>
                          {archived ? <span className="badge">archived</span> : null}
                          {session.streaming ? <span className="badge">streaming</span> : null}
                        </button>
                        <div className="conversation-actions">
                          <button
                            aria-label={`Rename ${title}`}
                            className="mini-button"
                            onClick={() => beginRename(session)}
                            type="button"
                          >
                            Rename
                          </button>
                          {archived ? (
                            <button
                              aria-label={`Restore ${title}`}
                              className="mini-button"
                              onClick={() => void restoreConversation(session.conversation.id)}
                              type="button"
                            >
                              Restore
                            </button>
                          ) : (
                            <button
                              aria-label={`Archive ${title}`}
                              className="mini-button"
                              onClick={() => void archiveConversation(session.conversation.id)}
                              type="button"
                            >
                              Archive
                            </button>
                          )}
                          <button
                            aria-label={`Delete ${title}`}
                            className="mini-button danger-text"
                            onClick={() => void deleteConversation(session.conversation.id)}
                            type="button"
                          >
                            Delete
                          </button>
                        </div>
                      </>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </nav>
        <div className="sidebar-foot">
          <span data-testid="provider-summary">
            {providers.chat.configured
              ? `Chat provider: ${providers.chat.model ?? "configured"}`
              : "Chat provider: not configured"}
          </span>
          <span>
            {providers.images.configured
              ? `Image provider: ${providers.images.model ?? "configured"}`
              : "Image provider: not configured"}
          </span>
          <div className="sidebar-artwork" aria-hidden="true">
            <div className="statue-wrapper" style={{ minHeight: "80px", opacity: "0.12", maxWidth: "140px", margin: "0.75rem auto 0" }}>
              <img src="/nous-girl-black.svg" alt="" className="statue" />
            </div>
          </div>
        </div>
      </aside>
      {sidebarOpen ? (
        <button
          aria-label="Close navigation overlay"
          className="sidebar-backdrop"
          onClick={() => setSidebarOpen(false)}
          type="button"
        />
      ) : null}

      <main className="chat-column" id="conversation">
        <header className="chat-header">
          <div className="header-left">
            <button
              aria-expanded={sidebarOpen}
              aria-label={sidebarOpen ? "Close conversations" : "Open conversations"}
              className="icon-button mobile-nav-button"
              onClick={() => setSidebarOpen((open) => !open)}
              type="button"
            >
              ☰
            </button>
            <div>
              <span className="eyebrow">{displayName}</span>
              <h1>{activeSession ? activeSession.conversation.title : "New conversation"}</h1>
            </div>
          </div>
          <div className="header-right">
            <span className="stream-rate" data-testid="stream-rate">
              {activeSession
                ? activeSession.streaming
                  ? activeSession.tokensPerSecond !== null
                    ? `${activeSession.tokensPerSecond.toFixed(1)} tok/s`
                    : "Streaming"
                  : activeSession.status === "Idle"
                    ? "Idle"
                    : activeSession.status
                : "Idle"}
            </span>
            <button
              className="secondary-button"
              onClick={() => {
                setPanelOpen(true);
                setPanelTab("settings");
              }}
              type="button"
            >
              Settings
            </button>
            <button
              aria-expanded={panelOpen}
              className="secondary-button"
              onClick={() => setPanelOpen((open) => !open)}
              type="button"
            >
              Context
            </button>
          </div>
        </header>

        {appError ? (
          <div className="banner-error" role="alert">
            {appError}
          </div>
        ) : null}

        <section aria-label="Messages" aria-live="polite" className="messages">
          {loading && !me ? (
            <div className="empty-state">
              <p className="muted">Loading workspace…</p>
            </div>
          ) : null}
          {!loading && me && !activeSession ? (
            <div className="empty-state-with-artwork">
              <div className="statue-wrapper" aria-hidden="true">
                <img src="/nous-girl-black.svg" alt="" className="statue" />
              </div>
              <div>
                <p className="eyebrow">{displayName}</p>
                <h1>Start a conversation.</h1>
                <p className="muted">
                  Create a conversation to talk with {displayName}. Provider status is shown
                  honestly and nothing is fabricated.
                </p>
                <button
                  className="primary-button"
                  onClick={() => void handleNewConversation()}
                  type="button"
                >
                  New conversation
                </button>
              </div>
            </div>
          ) : null}
          {activeSession ? (
            <>
              {activeSession.loadError ? (
                <div className="banner-error" role="alert">
                  {activeSession.loadError}
                </div>
              ) : null}
              {activeSession.loading && activeSession.messages.length === 0 ? (
                <p className="muted">Loading messages…</p>
              ) : null}
              {!activeSession.loading && activeSession.messages.length === 0 ? (
                <div className="empty-state-with-artwork">
                  <div className="statue-wrapper" aria-hidden="true">
                    <img src="/nous-girl-black.svg" alt="" className="statue" />
                  </div>
                  <div>
                    <p className="eyebrow">{displayName}</p>
                    <h1>Start a conversation.</h1>
                    <p className="muted">
                      Ask {displayName} something. Answers appear only from the configured
                      provider.
                    </p>
                  </div>
                </div>
              ) : null}
              {activeSession.messages.map((message) => (
                <MessageView agentName={displayName} key={message.id} message={message} />
              ))}
              {activeSession.error ? (
                <div className="chat-error" role="alert">
                  <strong>
                    {activeSession.errorCode === "provider_not_configured"
                      ? "Provider not configured"
                      : "Request failed"}
                  </strong>
                  <p>{activeSession.error}</p>
                  {activeSession.retryPrompt && !activeSession.streaming ? (
                    <button
                      className="secondary-button"
                      onClick={() =>
                        void startGeneration(
                          activeSession.conversation.id,
                          activeSession.retryPrompt as string,
                          true,
                        )
                      }
                      type="button"
                    >
                      Retry
                    </button>
                  ) : null}
                </div>
              ) : null}
              {!activeSession.error &&
              !activeSession.streaming &&
              activeSession.retryPrompt &&
              activeSession.status === "Stopped" ? (
                <div className="chat-error" role="status">
                  <strong>Generation stopped</strong>
                  <p>Partial output was cancelled. You can retry the request.</p>
                  <button
                    className="secondary-button"
                    onClick={() =>
                      void startGeneration(
                        activeSession.conversation.id,
                        activeSession.retryPrompt as string,
                        true,
                      )
                    }
                    type="button"
                  >
                    Retry
                  </button>
                </div>
              ) : null}
            </>
          ) : null}
        </section>

        {activeSession ? (
          <form className="composer" onSubmit={handleSend}>
            <textarea
              aria-label="Message"
              disabled={activeSession.streaming}
              onKeyDown={handleComposerKeyDown}
              onChange={(event) => {
                const value = event.target.value;
                updateSession(activeSession.conversation.id, (session) => ({
                  ...session,
                  draft: value,
                }));
              }}
              placeholder={`Message ${displayName}...`}
              rows={2}
              value={activeSession.draft}
            />
            {activeSession.streaming ? (
              <button
                className="secondary-button"
                onClick={() => cancelGeneration(activeSession.conversation.id)}
                type="button"
              >
                Stop
              </button>
            ) : (
              <button
                className="primary-button"
                disabled={!activeSession.draft.trim()}
                type="submit"
              >
                Send
              </button>
            )}
          </form>
        ) : null}
      </main>

      {panelOpen ? (
        <aside aria-label="Context panel" className="context-panel open" data-open={panelOpen}>
          <header className="panel-header">
            <div aria-label="Context" className="tabs" role="tablist">
              {(
                [
                  ["artifacts", "Artifacts"],
                  ["memory", "Memory"],
                  ["approvals", "Approvals"],
                  ["settings", "Settings"],
                ] as [PanelTab, string][]
              ).map(([tab, label]) => (
                <button
                  aria-selected={panelTab === tab}
                  className={`tab-button ${panelTab === tab ? "active" : ""}`}
                  key={tab}
                  onClick={() => setPanelTab(tab)}
                  role="tab"
                  type="button"
                >
                  {label}
                </button>
              ))}
            </div>
            <button
              aria-label="Close context panel"
              className="icon-button"
              onClick={() => setPanelOpen(false)}
              type="button"
            >
              ×
            </button>
          </header>
          <div className="panel-content">{renderPanel(activeSession)}</div>
        </aside>
      ) : null}
    </div>
  );
}
