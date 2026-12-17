export type TrustRank = 0 | 1 | 2;

export interface PersonStatus {
  id: string;
  subject_id: string;
  trust_rank: TrustRank;
  is_owner: boolean;
  capabilities: string[];
  is_delegated: boolean;
}

export interface ProviderState {
  configured: boolean;
  provider: string | null;
  model: string | null;
}

export interface ProviderStatus {
  chat: ProviderState;
  images: ProviderState;
  connectors?: Record<string, ProviderState>;
}

export interface MeResponse {
  person: PersonStatus;
  providers: ProviderStatus;
}

export interface SetupStatus {
  setup_required: boolean;
  agent_name: string;
  provider_configured: boolean;
}

export interface SetupInput {
  agent_name: string;
  username: string;
  password: string;
  provider_api_key: string;
  provider_model: string;
  provider_base_url: string;
}

export interface SetupModelsInput {
  provider_api_key: string;
  provider_base_url: string;
}

export interface Conversation {
  id: string;
  owner_person_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
}

export type MessageRole = "user" | "assistant" | "system";

export interface MessageRecord {
  id: string;
  conversation_id: string;
  actor_person_id: string;
  role: MessageRole;
  content: string;
  provenance: string;
  source: string;
  observed_at: string;
  created_at: string;
  edited_at?: string | null;
  archived_at?: string | null;
  memory_type?: string;
  importance?: number;
  confidence?: number;
  review_state?: string;
}

export interface Approval {
  id: string;
  requested_by_person_id: string;
  action: string;
  resource: string;
  parameters: Record<string, unknown>;
  reason: string;
  status: string;
  created_at: string;
  expires_at: string;
  decided_at: string | null;
  decided_by_person_id: string | null;
  decision_reason: string | null;
  consumed_at: string | null;
  expired_at?: string | null;
  request_id?: string | null;
  conversation_id?: string | null;
  side_effects?: string;
}

export type MemoryType = "fact" | "preference" | "event" | "note" | "summary";
export type MemoryProvenance = "stated" | "inferred" | "imported";
export type MemoryClaimStatus = "stated" | "inferred" | "disputed";

export interface MemoryRecord {
  id: string;
  owner_person_id: string;
  conversation_id: string;
  source_message_id: string | null;
  source_reference: string | null;
  created_by_person_id: string;
  updated_by_person_id: string;
  content: string;
  structured_value: Record<string, unknown> | null;
  memory_type: MemoryType;
  importance: number;
  confidence: number;
  provenance: MemoryProvenance;
  claim_status: MemoryClaimStatus;
  review_state: string;
  state: string;
  observed_at: string;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
  deleted_at: string | null;
  corrected_at: string | null;
  correction_reference: string | null;
  reviewed_at: string | null;
  dispute_reason: string | null;
}

export interface MemoryProposeInput {
  conversation_id: string;
  content: string;
  memory_type?: MemoryType;
  importance?: number;
  confidence?: number;
  provenance?: MemoryProvenance;
  reason?: string;
}

export interface MemoryUpdateInput {
  content?: string;
  memory_type?: MemoryType;
  importance?: number;
  confidence?: number;
  provenance?: MemoryProvenance;
  claim_status?: MemoryClaimStatus;
  correction_reference?: string;
  reason?: string;
}

export type ArtifactType =
  | "chart"
  | "table"
  | "image"
  | "code"
  | "file"
  | "text"
  | "markdown";

export interface Artifact {
  id: string;
  owner_person_id: string;
  conversation_id: string;
  source_message_id: string | null;
  artifact_type: ArtifactType;
  title: string;
  payload: Record<string, unknown>;
  provenance: string;
  status: "pending" | "ready" | "failed";
  error_code: string | null;
  error_message: string | null;
  provider: string | null;
  model: string | null;
  alt_text: string | null;
  content_url: string | null;
  created_at: string;
  updated_at: string;
  exported_at?: string;
}

export interface ChartSeries {
  name: string;
  labels?: string[];
  values?: number[];
  points?: [number, number][];
}

export interface ChartAnnotation {
  label: string;
  index?: number;
  series_index?: number;
}

export interface ChartSpec {
  chart_type: "line" | "bar" | "area" | "scatter" | "pie" | "donut" | "table";
  title?: string;
  labels?: string[];
  series?: ChartSeries[];
  columns?: string[];
  rows?: (string | number | boolean | null)[][];
  x_axis_label?: string;
  y_axis_label?: string;
  legend?: boolean;
  theme?: Record<string, unknown>;
  annotations?: ChartAnnotation[];
  source?: string;
}

export interface SSEEvent {
  event: string;
  data: Record<string, unknown>;
}

export interface ChatMessageInput {
  role: "user" | "assistant" | "system";
  content: string;
}

export interface ChatStreamInput {
  conversationId: string | null;
  requestId: string;
  messages: ChatMessageInput[];
  signal?: AbortSignal;
  onEvent: (event: SSEEvent) => void;
}

export interface ArtifactStreamInput {
  payload: {
    conversation_id: string;
    artifact_type: ArtifactType;
    title: string;
    payload: Record<string, unknown>;
    source_message_id?: string | null;
    provenance?: string;
    alt_text?: string | null;
    request_id?: string;
  };
  signal?: AbortSignal;
  onEvent: (event: SSEEvent) => void;
}

export interface ApiClient {
  discoverModels(input: SetupModelsInput): Promise<string[]>;
  getSetupStatus(): Promise<SetupStatus>;
  completeSetup(input: SetupInput): Promise<MeResponse>;
  login(username: string, password: string): Promise<MeResponse>;
  logout(): Promise<void>;
  getMe(): Promise<MeResponse>;
  listConversations(includeArchived?: boolean): Promise<Conversation[]>;
  createConversation(title?: string): Promise<Conversation>;
  renameConversation(id: string, title: string): Promise<Conversation>;
  archiveConversation(id: string): Promise<Conversation>;
  restoreConversation(id: string): Promise<Conversation>;
  deleteConversation(id: string): Promise<void>;
  listMessages(conversationId: string): Promise<MessageRecord[]>;
  appendMessage(
    conversationId: string,
    input: { role: "user" | "assistant"; content: string; provenance?: string; source?: string },
  ): Promise<MessageRecord>;
  streamChat(input: ChatStreamInput): Promise<void>;
  streamArtifact(input: ArtifactStreamInput): Promise<void>;
  listApprovals(params?: {
    conversationId?: string;
    status?: string;
  }): Promise<Approval[]>;
  decideApproval(id: string, decision: "approve" | "deny", reason?: string): Promise<Approval>;
  listRecentMemories(conversationId: string, includeProposed?: boolean): Promise<MemoryRecord[]>;
  listArchivedMemories(
    conversationId: string,
    includeProposed?: boolean,
  ): Promise<MemoryRecord[]>;
  searchMemories(
    query: string,
    conversationId?: string,
    includeArchived?: boolean,
  ): Promise<MemoryRecord[]>;
  proposeMemory(input: MemoryProposeInput): Promise<MemoryRecord>;
  commitMemory(id: string): Promise<MemoryRecord>;
  correctMemory(id: string, input: MemoryUpdateInput): Promise<MemoryRecord>;
  disputeMemory(id: string, reason: string): Promise<MemoryRecord>;
  archiveMemory(id: string): Promise<MemoryRecord>;
  restoreMemory(id: string): Promise<MemoryRecord>;
  deleteMemory(id: string): Promise<void>;
  exportMemories(
    conversationId: string,
    includeArchived?: boolean,
  ): Promise<{ conversation_id: string; record_count: number; records: MemoryRecord[] }>;
  listArtifacts(conversationId: string): Promise<Artifact[]>;
  getArtifact(id: string): Promise<Artifact>;
  deleteArtifact(id: string): Promise<void>;
  retryArtifact(id: string): Promise<Artifact>;
  exportArtifact(id: string): Promise<Artifact>;
  getArtifactImage(
    id: string,
    signal?: AbortSignal,
  ): Promise<{ url: string; mediaType: string }>;
}
