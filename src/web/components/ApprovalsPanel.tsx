"use client";

import { useState } from "react";

import type { Approval, PersonStatus } from "../lib/types";

function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function formatParameter(value: unknown): string {
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function ApprovalsPanel({
  approvals,
  person,
  loading = false,
  error = null,
  onDecide,
  onRefresh,
}: {
  approvals: Approval[];
  person: PersonStatus;
  loading?: boolean;
  error?: string | null;
  onDecide: (approval: Approval, decision: "approve" | "deny") => Promise<void>;
  onRefresh?: () => Promise<void>;
}) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  async function decide(approval: Approval, decision: "approve" | "deny") {
    setActionError(null);
    setBusyId(approval.id);
    try {
      await onDecide(approval, decision);
    } catch (caught) {
      setActionError(
        caught instanceof Error && caught.message
          ? caught.message
          : "The approval decision could not be saved.",
      );
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="panel-section">
      <div className="panel-section-head">
        <h2>Approvals</h2>
        {onRefresh ? (
          <button className="mini-button" onClick={() => void onRefresh()} type="button">
            Refresh
          </button>
        ) : null}
      </div>
      {error ? (
        <div className="panel-error" role="alert">
          {error}
        </div>
      ) : null}
      {actionError ? (
        <div className="panel-error" role="alert">
          {actionError}
        </div>
      ) : null}
      {loading ? <p className="muted">Loading approvals…</p> : null}
      {!loading && approvals.length === 0 ? (
        <p className="panel-empty">No approval requests for this conversation.</p>
      ) : null}
      <div className="card-list">
        {approvals.map((approval) => {
          const canDecide =
            person.is_owner &&
            approval.status === "pending" &&
            approval.requested_by_person_id !== person.id;
          const isOwnRequest = approval.requested_by_person_id === person.id;
          const parameters = Object.entries(approval.parameters ?? {}).sort(([a], [b]) =>
            a.localeCompare(b),
          );
          return (
            <article
              className={`approval-card status-${approval.status}`}
              data-testid={`approval-${approval.id}`}
              key={approval.id}
            >
              <header className="card-head">
                <code className="action-code">{approval.action}</code>
                <span className={`badge badge-${approval.status}`}>{approval.status}</span>
              </header>
              <p className="card-primary">{approval.resource}</p>
              {approval.reason ? <p className="card-note">{approval.reason}</p> : null}
              <dl className="meta-grid">
                <div>
                  <dt>Requester</dt>
                  <dd>{isOwnRequest ? `${approval.requested_by_person_id} (you)` : approval.requested_by_person_id}</dd>
                </div>
                <div>
                  <dt>Approver status</dt>
                  <dd>
                    {approval.decided_by_person_id
                      ? `${approval.status} by ${approval.decided_by_person_id}`
                      : approval.status === "pending"
                        ? "Awaiting owner decision"
                        : approval.status}
                  </dd>
                </div>
                <div>
                  <dt>Expires</dt>
                  <dd>{formatTime(approval.expires_at)}</dd>
                </div>
                <div>
                  <dt>Use</dt>
                  <dd>
                    {approval.consumed_at
                      ? `Consumed ${formatTime(approval.consumed_at)}`
                      : "One-time single-use approval"}
                  </dd>
                </div>
              </dl>
              <div className="parameters-block">
                <span className="field-label">Exact parameters</span>
                {parameters.length === 0 ? (
                  <span className="muted">None</span>
                ) : (
                  <ul className="parameter-list">
                    {parameters.map(([key, value]) => (
                      <li key={key}>
                        <code>{key}</code>: {formatParameter(value)}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              {approval.side_effects ? (
                <p className="side-effects">
                  <span className="field-label">Side effects:</span> {approval.side_effects}
                </p>
              ) : null}
              {approval.decision_reason ? (
                <p className="card-note">Decision note: {approval.decision_reason}</p>
              ) : null}
              {canDecide ? (
                <div className="card-actions">
                  <button
                    className="primary-button"
                    disabled={busyId === approval.id}
                    onClick={() => void decide(approval, "approve")}
                    type="button"
                  >
                    Approve
                  </button>
                  <button
                    className="secondary-button"
                    disabled={busyId === approval.id}
                    onClick={() => void decide(approval, "deny")}
                    type="button"
                  >
                    Deny
                  </button>
                </div>
              ) : approval.status === "pending" ? (
                <p className="muted approval-hint">
                  {isOwnRequest
                    ? "You cannot approve your own request. Owner approval is required."
                    : "Owner approval required."}
                </p>
              ) : null}
            </article>
          );
        })}
      </div>
    </div>
  );
}
