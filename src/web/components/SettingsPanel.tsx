"use client";

import { FormEvent, useState } from "react";

import type { PersonStatus, ProviderStatus } from "../lib/types";
import type { SessionState } from "../lib/uiTypes";

function rankLabel(person: PersonStatus): string {
  if (person.trust_rank === 0) return "Owner (rank 0)";
  if (person.trust_rank === 1) return "Trusted (rank 1)";
  return "Public (rank 2)";
}

function ProviderRow({
  label,
  configured,
  provider,
  model,
}: {
  label: string;
  configured: boolean;
  provider: string | null;
  model: string | null;
}) {
  return (
    <dl className="meta-grid settings-grid">
      <div>
        <dt>{label} provider</dt>
        <dd>{configured ? `Configured${provider ? ` (${provider})` : ""}` : "Not configured"}</dd>
      </div>
      <div>
        <dt>{label} model</dt>
        <dd>{configured && model ? model : "No model configured"}</dd>
      </div>
    </dl>
  );
}

export function SettingsPanel({
  person,
  providers,
  agentName,
  onAgentNameChange,
  theme,
  onThemeChange,
  showArchived,
  onShowArchivedChange,
  tokenConfigured,
  onSaveToken,
  onClearToken,
  activeSession,
  memoryAvailable,
  authNotice,
}: {
  person: PersonStatus;
  providers: ProviderStatus;
  agentName: string;
  onAgentNameChange: (value: string) => void;
  theme: "dark" | "light";
  onThemeChange: (value: "dark" | "light") => void;
  showArchived: boolean;
  onShowArchivedChange: (value: boolean) => void;
  tokenConfigured: boolean;
  onSaveToken: (token: string) => void;
  onClearToken: () => void;
  activeSession: SessionState | null;
  memoryAvailable: boolean;
  authNotice?: string | null;
}) {
  const [tokenInput, setTokenInput] = useState("");
  const pendingApprovals = activeSession
    ? activeSession.approvals.filter((approval) => approval.status === "pending").length
    : 0;

  function submitToken(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!tokenInput.trim()) return;
    onSaveToken(tokenInput.trim());
    setTokenInput("");
  }

  return (
    <div className="panel-section settings-panel">
      <div className="panel-section-head">
        <h2>Settings</h2>
        <span className="badge">{rankLabel(person)}</span>
      </div>
      {authNotice ? (
        <div className="panel-error" role="alert">
          {authNotice}
        </div>
      ) : null}

      <section className="settings-block">
        <h3>Agent</h3>
        {person.is_owner ? (
          <label className="field-label" htmlFor="agent-display-name">
            Agent display name
            <input
              aria-label="Agent display name"
              id="agent-display-name"
              maxLength={64}
              onChange={(event) => onAgentNameChange(event.target.value)}
              value={agentName}
            />
          </label>
        ) : (
          <p className="muted">
            Agent display name: {agentName.trim() || "the agent"} (owner-managed)
          </p>
        )}
      </section>

      <section className="settings-block">
        <h3>Theme</h3>
        <div className="form-row">
          <span className="muted">Current theme: {theme}</span>
          <button
            className="secondary-button"
            onClick={() => onThemeChange(theme === "dark" ? "light" : "dark")}
            type="button"
          >
            {theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
          </button>
        </div>
      </section>

      <section className="settings-block">
        <h3>Provider status</h3>
        <ProviderRow
          configured={providers.chat.configured}
          label="Chat"
          model={providers.chat.model}
          provider={providers.chat.provider}
        />
        {!providers.chat.configured ? (
          <p className="muted">
            Chat provider is not configured. Set PROVIDER_API_KEY and PROVIDER_MODEL on the
            server before expecting answers.
          </p>
        ) : null}
        <ProviderRow
          configured={providers.images.configured}
          label="Image"
          model={providers.images.model}
          provider={providers.images.provider}
        />
        {!providers.images.configured ? (
          <p className="muted">
            Image provider is not configured. Set IMAGE_PROVIDER_API_KEY and
            IMAGE_PROVIDER_MODEL on the server to generate images.
          </p>
        ) : null}
      </section>

      <section className="settings-block">
        <h3>Memory settings</h3>
        <p>
          {memoryAvailable
            ? "Memory agent enabled for authorized conversations. Recent and archived tiers are scoped to the authenticated person."
            : "Memory is not available for public chat."}
        </p>
        {activeSession && memoryAvailable ? (
          <p className="muted">
            This conversation: {activeSession.memories.length} recent ·{" "}
            {activeSession.archivedMemories.length} archived
          </p>
        ) : null}
      </section>

      <section className="settings-block">
        <h3>Conversation preferences</h3>
        <label className="checkbox-row">
          <input
            checked={showArchived}
            onChange={(event) => onShowArchivedChange(event.target.checked)}
            type="checkbox"
          />
          Show archived conversations
        </label>
        <p className="muted">Drafts, streaming state, artifacts, and memory context stay isolated per conversation.</p>
      </section>

      <section className="settings-block">
        <h3>Approval settings</h3>
        <p>
          Only the owner (rank 0) can approve or deny requests. Approvals are one-time,
          single-use, and bound to exact action parameters.
        </p>
        <p className="muted">
          Pending approvals in this conversation: {pendingApprovals}
        </p>
      </section>

      <section className="settings-block">
        <h3>Session and security</h3>
        <dl className="meta-grid settings-grid">
          <div>
            <dt>Signed in as</dt>
            <dd>{person.subject_id}</dd>
          </div>
          <div>
            <dt>Rank</dt>
            <dd>{rankLabel(person)}</dd>
          </div>
          <div>
            <dt>Access token</dt>
            <dd>{tokenConfigured ? "Configured" : "Not configured"}</dd>
          </div>
        </dl>
        <form className="inline-form" onSubmit={submitToken}>
          <label className="field-label" htmlFor="access-token">
            Access token
          </label>
          <input
            aria-label="Access token"
            autoComplete="off"
            id="access-token"
            onChange={(event) => setTokenInput(event.target.value)}
            placeholder="Enter an API bearer token"
            type="password"
            value={tokenInput}
          />
          <div className="card-actions">
            <button className="secondary-button" disabled={!tokenInput.trim()} type="submit">
              Save token
            </button>
            {tokenConfigured ? (
              <button className="secondary-button" onClick={onClearToken} type="button">
                Clear token
              </button>
            ) : null}
          </div>
          <p className="muted">Tokens are sent as Authorization headers and are never displayed after saving.</p>
        </form>
      </section>

      <section className="settings-block">
        <h3>Connector status</h3>
        <p className="muted">
          Connectors (Discord, Telegram, email): not configured. Connector interfaces exist for
          future phases and connector metadata is never identity proof.
        </p>
      </section>
    </div>
  );
}
