"use client";

import { useEffect, useState } from "react";

import type { ApiClient, Artifact, ChartSpec } from "../lib/types";
import { Chart } from "./Chart";
import { CodeBlock, Markdown } from "./Markdown";

export interface ArtifactPanelActions {
  refresh: () => Promise<void>;
  remove: (id: string) => Promise<void>;
  retry: (id: string) => Promise<Artifact>;
  export: (id: string) => Promise<Artifact>;
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function ArtifactImage({ artifact, api }: { artifact: Artifact; api: ApiClient }) {
  const [image, setImage] = useState<{
    status: "idle" | "loading" | "ready" | "error";
    url?: string;
    message?: string;
  }>({ status: "idle" });

  useEffect(() => {
    if (artifact.status !== "ready" || !artifact.content_url) {
      setImage({ status: "idle" });
      return;
    }
    const controller = new AbortController();
    let active = true;
    let createdUrl: string | null = null;
    setImage({ status: "loading" });
    api
      .getArtifactImage(artifact.id, controller.signal)
      .then(({ url }) => {
        if (!active) {
          if (url.startsWith("blob:")) URL.revokeObjectURL(url);
          return;
        }
        createdUrl = url;
        setImage({ status: "ready", url });
      })
      .catch((caught) => {
        if (!active || (caught instanceof DOMException && caught.name === "AbortError")) return;
        setImage({
          status: "error",
          message:
            caught instanceof Error && caught.message
              ? caught.message
              : "The image could not be loaded.",
        });
      });
    return () => {
      active = false;
      controller.abort();
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [api, artifact.id, artifact.status, artifact.content_url]);

  if (artifact.status === "pending") {
    return (
      <div className="image-state" role="status">
        Generating image…
      </div>
    );
  }
  if (artifact.status === "failed") {
    if (artifact.error_code === "provider_not_configured") {
      return (
        <div
          className="image-state image-unavailable"
          data-error-code="provider_not_configured"
          role="status"
        >
          <strong>Image provider is not configured.</strong>
          <p>
            Set IMAGE_PROVIDER_API_KEY and IMAGE_PROVIDER_MODEL on the server to enable
            image generation.
          </p>
        </div>
      );
    }
    return (
      <div className="artifact-error" role="alert">
        Image generation failed ({artifact.error_code ?? "artifact_failed"}):{" "}
        {artifact.error_message ?? "The provider did not complete the request."}
      </div>
    );
  }
  if (artifact.status !== "ready") return null;
  if (image.status === "loading" || image.status === "idle") {
    return (
      <div className="image-state" role="status">
        Loading image…
      </div>
    );
  }
  if (image.status === "error") {
    return (
      <div className="artifact-error" role="alert">
        {image.message}
      </div>
    );
  }
  return (
    <figure className="image-figure">
      <img
        alt={artifact.alt_text || "Generated image"}
        className="artifact-image"
        src={image.url}
      />
      <figcaption className="provenance-line">
        Provider: {artifact.provider ?? "image provider"}
        {artifact.model ? ` · Model: ${artifact.model}` : ""}
      </figcaption>
    </figure>
  );
}

function ArtifactBody({ artifact, api }: { artifact: Artifact; api: ApiClient }) {
  if (artifact.status === "pending" && artifact.artifact_type !== "image") {
    return (
      <div className="image-state" role="status">
        Artifact is pending…
      </div>
    );
  }
  if (artifact.artifact_type === "image") {
    return <ArtifactImage api={api} artifact={artifact} />;
  }
  if (artifact.status === "failed") {
    return (
      <div className="artifact-error" role="alert">
        Artifact failed ({artifact.error_code ?? "artifact_failed"}):{" "}
        {artifact.error_message ?? "The artifact could not be created."}
      </div>
    );
  }
  const payload = artifact.payload ?? {};
  if (artifact.artifact_type === "chart") {
    return <Chart spec={payload as unknown as ChartSpec} />;
  }
  if (artifact.artifact_type === "table") {
    const columns = Array.isArray(payload.columns) ? payload.columns : null;
    const rows = Array.isArray(payload.rows) ? payload.rows : null;
    if (!columns || !rows) {
      return (
        <div className="artifact-error" role="alert">
          Table data is unavailable.
        </div>
      );
    }
    return (
      <Chart
        spec={
          {
            chart_type: "table",
            columns: columns as string[],
            rows: rows as (string | number | boolean | null)[][],
            title: artifact.title,
          } satisfies ChartSpec
        }
      />
    );
  }
  if (artifact.artifact_type === "markdown") {
    const content = typeof payload.content === "string" ? payload.content : "";
    return content ? <Markdown content={content} /> : <p className="panel-empty">Markdown content is unavailable.</p>;
  }
  if (artifact.artifact_type === "code") {
    const content = typeof payload.content === "string" ? payload.content : "";
    if (!content) {
      return <p className="panel-empty">Code content is unavailable.</p>;
    }
    return (
      <CodeBlock
        code={content}
        language={typeof payload.language === "string" ? payload.language : undefined}
      />
    );
  }
  if (artifact.artifact_type === "file") {
    const content = typeof payload.content === "string" ? payload.content : "";
    return (
      <div className="file-artifact">
        <p className="provenance-line">
          {typeof payload.filename === "string" ? payload.filename : "file"} ·{" "}
          {typeof payload.media_type === "string" ? payload.media_type : "application/octet-stream"}
        </p>
        {content ? <pre className="text-artifact">{content}</pre> : null}
      </div>
    );
  }
  const content = typeof payload.content === "string" ? payload.content : "";
  return content ? (
    <pre className="text-artifact">{content}</pre>
  ) : (
    <p className="panel-empty">Text content is unavailable.</p>
  );
}

function downloadArtifact(artifact: Artifact) {
  const blob = new Blob([JSON.stringify(artifact, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  const safeName = artifact.title.replace(/[^A-Za-z0-9._-]+/g, "-") || "artifact";
  link.href = url;
  link.download = `${safeName}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function ArtifactCard({
  artifact,
  api,
  canWrite,
  actions,
}: {
  artifact: Artifact;
  api: ApiClient;
  canWrite: boolean;
  actions: ArtifactPanelActions;
}) {
  const [busy, setBusy] = useState(false);
  const [cardError, setCardError] = useState<string | null>(null);
  const [exported, setExported] = useState(false);

  async function run(action: () => Promise<void>) {
    setCardError(null);
    setBusy(true);
    try {
      await action();
    } catch (caught) {
      setCardError(
        caught instanceof Error && caught.message
          ? caught.message
          : "The artifact action failed.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className={`artifact-card status-${artifact.status}`} data-testid={`artifact-${artifact.id}`}>
      <header className="card-head">
        <h3>{artifact.title}</h3>
        <span className="badge">{artifact.artifact_type}</span>
        <span className={`badge badge-${artifact.status}`}>{artifact.status}</span>
      </header>
      <dl className="meta-grid">
        <div>
          <dt>Provenance</dt>
          <dd>{artifact.provenance}</dd>
        </div>
        {artifact.provider ? (
          <div>
            <dt>Provider</dt>
            <dd>{artifact.provider}</dd>
          </div>
        ) : null}
        {artifact.model ? (
          <div>
            <dt>Model</dt>
            <dd>{artifact.model}</dd>
          </div>
        ) : null}
        <div>
          <dt>Updated</dt>
          <dd>{formatDate(artifact.updated_at)}</dd>
        </div>
      </dl>
      {cardError ? (
        <div className="panel-error" role="alert">
          {cardError}
        </div>
      ) : null}
      <div className="artifact-body">
        <ArtifactBody api={api} artifact={artifact} />
      </div>
      <div className="card-actions wrap">
        <button
          className="secondary-button"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const exportedArtifact = await actions.export(artifact.id);
              downloadArtifact(exportedArtifact);
              setExported(true);
            })
          }
          type="button"
        >
          {exported ? "Exported" : "Export"}
        </button>
        {canWrite && artifact.artifact_type === "image" && artifact.status === "failed" ? (
          <button
            className="primary-button"
            disabled={busy}
            onClick={() => void run(async () => { await actions.retry(artifact.id); })}
            type="button"
          >
            Retry
          </button>
        ) : null}
        {canWrite ? (
          <button
            className="danger-button"
            disabled={busy}
            onClick={() => void run(async () => { await actions.remove(artifact.id); })}
            type="button"
          >
            Delete
          </button>
        ) : null}
      </div>
    </article>
  );
}

export function ArtifactPanel({
  artifacts,
  loaded,
  error,
  canWrite,
  api,
  actions,
}: {
  artifacts: Artifact[];
  loaded: boolean;
  error: string | null;
  canWrite: boolean;
  api: ApiClient;
  actions: ArtifactPanelActions;
}) {
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  async function refresh() {
    setRefreshError(null);
    setRefreshing(true);
    try {
      await actions.refresh();
    } catch (caught) {
      setRefreshError(
        caught instanceof Error && caught.message ? caught.message : "Artifacts could not be loaded.",
      );
    } finally {
      setRefreshing(false);
    }
  }

  return (
    <div className="panel-section">
      <div className="panel-section-head">
        <h2>Artifacts</h2>
        <button
          className="mini-button"
          disabled={refreshing}
          onClick={() => void refresh()}
          type="button"
        >
          Refresh
        </button>
      </div>
      {error ? (
        <div className="panel-error" role="alert">
          {error}
        </div>
      ) : null}
      {refreshError ? (
        <div className="panel-error" role="alert">
          {refreshError}
        </div>
      ) : null}
      {!loaded ? <p className="muted">Loading artifacts…</p> : null}
      {loaded && artifacts.length === 0 ? (
        <p className="panel-empty">No artifacts for this conversation.</p>
      ) : null}
      <div className="card-list">
        {artifacts.map((artifact) => (
          <ArtifactCard
            actions={actions}
            api={api}
            artifact={artifact}
            canWrite={canWrite}
            key={artifact.id}
          />
        ))}
      </div>
    </div>
  );
}
