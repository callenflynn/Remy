"use client";

import { FormEvent, useState } from "react";

import type {
  MemoryProposeInput,
  MemoryRecord,
  MemoryType,
  MemoryUpdateInput,
} from "../lib/types";

export interface MemoryPanelActions {
  propose: (input: Omit<MemoryProposeInput, "conversation_id">) => Promise<MemoryRecord>;
  commit: (id: string) => Promise<MemoryRecord>;
  correct: (id: string, input: MemoryUpdateInput) => Promise<MemoryRecord>;
  dispute: (id: string, reason: string) => Promise<MemoryRecord>;
  archive: (id: string) => Promise<MemoryRecord>;
  restore: (id: string) => Promise<MemoryRecord>;
  remove: (id: string) => Promise<void>;
  search: (query: string, includeArchived: boolean) => Promise<MemoryRecord[]>;
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function MemoryCard({
  record,
  canWrite,
  onCommit,
  onCorrect,
  onDispute,
  onArchive,
  onRestore,
  onDelete,
}: {
  record: MemoryRecord;
  canWrite: boolean;
  onCommit: (record: MemoryRecord) => Promise<void>;
  onCorrect: (record: MemoryRecord, content: string) => Promise<void>;
  onDispute: (record: MemoryRecord, reason: string) => Promise<void>;
  onArchive: (record: MemoryRecord) => Promise<void>;
  onRestore: (record: MemoryRecord) => Promise<void>;
  onDelete: (record: MemoryRecord) => Promise<void>;
}) {
  const [mode, setMode] = useState<"view" | "correct" | "dispute">("view");
  const [correction, setCorrection] = useState(record.content);
  const [disputeReason, setDisputeReason] = useState("");
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className="memory-card" data-testid={`memory-${record.id}`}>
      <header className="card-head">
        <span className={`badge claim-${record.claim_status}`}>{record.claim_status}</span>
        <span className="badge">{record.memory_type}</span>
        <span className="badge">{record.review_state}</span>
        <span className="badge badge-state">{record.state}</span>
      </header>
      <p className="memory-content">{record.content}</p>
      <dl className="meta-grid">
        <div>
          <dt>Provenance</dt>
          <dd>{record.provenance}</dd>
        </div>
        <div>
          <dt>Confidence</dt>
          <dd>{record.confidence.toFixed(2)}</dd>
        </div>
        <div>
          <dt>Importance</dt>
          <dd>{record.importance}</dd>
        </div>
        <div>
          <dt>Observed</dt>
          <dd>{formatDate(record.observed_at)}</dd>
        </div>
        {record.source_reference ? (
          <div>
            <dt>Source</dt>
            <dd>{record.source_reference}</dd>
          </div>
        ) : null}
        {record.correction_reference ? (
          <div>
            <dt>Correction ref</dt>
            <dd>{record.correction_reference}</dd>
          </div>
        ) : null}
      </dl>
      {record.dispute_reason ? (
        <p className="card-note">Disputed: {record.dispute_reason}</p>
      ) : null}
      {mode === "correct" ? (
        <div className="inline-form">
          <label className="field-label" htmlFor={`correct-${record.id}`}>
            Correct memory content
          </label>
          <textarea
            aria-label="Correct memory content"
            id={`correct-${record.id}`}
            onChange={(event) => setCorrection(event.target.value)}
            rows={3}
            value={correction}
          />
          <div className="card-actions">
            <button
              className="primary-button"
              disabled={busy || !correction.trim()}
              onClick={() =>
                void run(async () => {
                  await onCorrect(record, correction.trim());
                  setMode("view");
                })
              }
              type="button"
            >
              Save correction
            </button>
            <button className="secondary-button" onClick={() => setMode("view")} type="button">
              Cancel
            </button>
          </div>
        </div>
      ) : null}
      {mode === "dispute" ? (
        <div className="inline-form">
          <label className="field-label" htmlFor={`dispute-${record.id}`}>
            Dispute reason
          </label>
          <input
            aria-label="Dispute reason"
            id={`dispute-${record.id}`}
            onChange={(event) => setDisputeReason(event.target.value)}
            value={disputeReason}
          />
          <div className="card-actions">
            <button
              className="primary-button"
              disabled={busy || !disputeReason.trim()}
              onClick={() =>
                void run(async () => {
                  await onDispute(record, disputeReason.trim());
                  setDisputeReason("");
                  setMode("view");
                })
              }
              type="button"
            >
              Confirm dispute
            </button>
            <button className="secondary-button" onClick={() => setMode("view")} type="button">
              Cancel
            </button>
          </div>
        </div>
      ) : null}
      {canWrite && mode === "view" ? (
        <div className="card-actions wrap">
          {record.review_state === "proposed" ? (
            <button
              className="primary-button"
              disabled={busy}
              onClick={() => void run(() => onCommit(record))}
              type="button"
            >
              Commit
            </button>
          ) : null}
          <button
            className="secondary-button"
            disabled={busy}
            onClick={() => {
              setCorrection(record.content);
              setMode("correct");
            }}
            type="button"
          >
            Correct
          </button>
          <button
            className="secondary-button"
            disabled={busy}
            onClick={() => setMode("dispute")}
            type="button"
          >
            Dispute
          </button>
          {record.state === "active" ? (
            <button
              className="secondary-button"
              disabled={busy}
              onClick={() => void run(() => onArchive(record))}
              type="button"
            >
              Archive
            </button>
          ) : null}
          {record.state === "archived" ? (
            <button
              className="secondary-button"
              disabled={busy}
              onClick={() => void run(() => onRestore(record))}
              type="button"
            >
              Restore
            </button>
          ) : null}
          <button
            className="danger-button"
            disabled={busy}
            onClick={() => void run(() => onDelete(record))}
            type="button"
          >
            Delete
          </button>
        </div>
      ) : null}
    </article>
  );
}

export function MemoryPanel({
  records,
  archived,
  loaded,
  error,
  canRead,
  canWrite,
  actions,
  localMode = false,
}: {
  records: MemoryRecord[];
  archived: MemoryRecord[];
  loaded: boolean;
  error: string | null;
  canRead: boolean;
  canWrite: boolean;
  actions: MemoryPanelActions;
  localMode?: boolean;
}) {
  const [content, setContent] = useState("");
  const [memoryType, setMemoryType] = useState<MemoryType>("note");
  const [provenance, setProvenance] = useState<"stated" | "inferred">("stated");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [includeArchived, setIncludeArchived] = useState(false);
  const [searchResults, setSearchResults] = useState<MemoryRecord[] | null>(null);

  async function propose(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!content.trim() || busy) return;
    setActionError(null);
    setBusy(true);
    try {
      await actions.propose({
        content: content.trim(),
        memory_type: memoryType,
        provenance,
        importance: 1,
      });
      setContent("");
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "The memory could not be proposed.");
    } finally {
      setBusy(false);
    }
  }

  async function runAction(
    record: MemoryRecord,
    action: () => Promise<MemoryRecord | void>,
  ) {
    setActionError(null);
    setBusy(true);
    try {
      const updated = await action();
      setSearchResults((current) => {
        if (!current) return current;
        if (!updated) return current.filter((item) => item.id !== record.id);
        return current.map((item) => (item.id === updated.id ? updated : item));
      });
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "The memory action failed.");
    } finally {
      setBusy(false);
    }
  }

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!searchQuery.trim() || busy) return;
    setActionError(null);
    setBusy(true);
    try {
      const results = await actions.search(searchQuery.trim(), includeArchived);
      setSearchResults(results);
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Memory search failed.");
    } finally {
      setBusy(false);
    }
  }

  if (!canRead || localMode) {
    return (
      <div className="panel-section">
        <h2>Memory</h2>
        <p className="panel-empty">
          Memory is not available for public chat. Authorized conversations have scoped memory access.
        </p>
      </div>
    );
  }

  const cardProps = {
    canWrite,
    onCommit: (record: MemoryRecord) => runAction(record, () => actions.commit(record.id)),
    onCorrect: (record: MemoryRecord, nextContent: string) =>
      runAction(record, () =>
        actions.correct(record.id, { content: nextContent, reason: "Corrected in web app" }),
      ),
    onDispute: (record: MemoryRecord, reason: string) =>
      runAction(record, () => actions.dispute(record.id, reason)),
    onArchive: (record: MemoryRecord) => runAction(record, () => actions.archive(record.id)),
    onRestore: (record: MemoryRecord) => runAction(record, () => actions.restore(record.id)),
    onDelete: (record: MemoryRecord) => runAction(record, () => actions.remove(record.id)),
  };

  return (
    <div className="panel-section">
      <div className="panel-section-head">
        <h2>Memory</h2>
        <span className="muted">Recent {records.length} · Archived {archived.length}</span>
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
      {!loaded ? <p className="muted">Loading memory…</p> : null}

      {canWrite ? (
        <form className="inline-form memory-form" onSubmit={propose}>
          <h3>Remember</h3>
          <label className="field-label" htmlFor="memory-content">
            Memory content
          </label>
          <textarea
            aria-label="Memory content"
            id="memory-content"
            onChange={(event) => setContent(event.target.value)}
            placeholder="Propose a memory for this conversation"
            rows={3}
            value={content}
          />
          <div className="form-row">
            <label>
              <span className="field-label">Type</span>
              <select
                aria-label="Memory type"
                onChange={(event) => setMemoryType(event.target.value as MemoryType)}
                value={memoryType}
              >
                <option value="note">note</option>
                <option value="fact">fact</option>
                <option value="preference">preference</option>
                <option value="event">event</option>
                <option value="summary">summary</option>
              </select>
            </label>
            <label>
              <span className="field-label">Provenance</span>
              <select
                aria-label="Memory provenance"
                onChange={(event) =>
                  setProvenance(event.target.value as "stated" | "inferred")
                }
                value={provenance}
              >
                <option value="stated">stated</option>
                <option value="inferred">inferred</option>
              </select>
            </label>
          </div>
          <div className="card-actions">
            <button className="primary-button" disabled={busy || !content.trim()} type="submit">
              Propose memory
            </button>
          </div>
        </form>
      ) : (
        <p className="muted">Read-only memory access. Write capability is required to change records.</p>
      )}

      <form className="inline-form search-form" onSubmit={search}>
        <label className="field-label" htmlFor="memory-search">
          Search memories
        </label>
        <div className="form-row">
          <input
            aria-label="Search memories"
            id="memory-search"
            onChange={(event) => setSearchQuery(event.target.value)}
            placeholder="Search authorized memory"
            value={searchQuery}
          />
          <button className="secondary-button" disabled={busy || !searchQuery.trim()} type="submit">
            Search
          </button>
        </div>
        <label className="checkbox-row">
          <input
            checked={includeArchived}
            onChange={(event) => setIncludeArchived(event.target.checked)}
            type="checkbox"
          />
          Include archived
        </label>
      </form>
      {searchResults !== null ? (
        <section className="memory-subsection">
          <div className="panel-section-head">
            <h3>Search results</h3>
            <button
              className="mini-button"
              onClick={() => setSearchResults(null)}
              type="button"
            >
              Clear
            </button>
          </div>
          {searchResults.length === 0 ? (
            <p className="panel-empty">No matching memories.</p>
          ) : (
            <div className="card-list">
              {searchResults.map((record) => (
                <MemoryCard key={record.id} record={record} {...cardProps} />
              ))}
            </div>
          )}
        </section>
      ) : null}

      <section className="memory-subsection">
        <h3>Recent</h3>
        {loaded && records.length === 0 ? (
          <p className="panel-empty">No recent memories for this conversation.</p>
        ) : (
          <div className="card-list">
            {records.map((record) => (
              <MemoryCard key={record.id} record={record} {...cardProps} />
            ))}
          </div>
        )}
      </section>
      <section className="memory-subsection">
        <h3>Archived</h3>
        {loaded && archived.length === 0 ? (
          <p className="panel-empty">No archived memories.</p>
        ) : (
          <div className="card-list">
            {archived.map((record) => (
              <MemoryCard key={record.id} record={record} {...cardProps} />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
