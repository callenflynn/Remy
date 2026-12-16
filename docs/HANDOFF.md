# Remy Hermes migration handoff

## Current phase

Remy is in the verified authorization, scoped-memory, artifact, and web-application phase. The vendored Hermes runtime under `src/core/` remains preserved behind the stripped runtime layout. The Remy platform code under `src/` implements trust-ranked identity, scoped grants, append-only audit, persistent approvals, a narrow exact-action registry, durable SQL memory records, bounded pruning, explicit conversation sharing, validated scoped artifacts, a server-side image provider boundary, typed SSE events, and a Next.js web application.

All paths in this handoff are relative to the repository root. Commands run from the repository root and do not require a machine-specific path.

The visible assistant is called "the agent" by default. The owner can change the browser display name in settings; do not hard-code "Remy" as the assistant name.

## Repository and branch state

- `origin/main` is `84050d00` (`feat: strengthen Remy landing page positioning`). The landing page under `website/` is unchanged relative to that base.
- At takeover audit, `origin/feat/remy-core` pointed at the broken partial tip `e2d493df`. A detached baseline worktree reproduced 25 failing backend tests and a Ruff failure on that remote tip.
- The reconstructed local branch `feat/remy-core` is a fast-forward descendant of the remote history (no force-push, no history deletion). Logical commits include:
  - `86f7f268` fix repair incomplete remote branch state
  - `6fab863d` merge `origin/main` while preserving `website/`
  - `98b3c4f4` approvals, exact actions, and schema groundwork
  - `d6e433c7` SQL memory records, bounded pruning, and share lifecycle
  - `8aebcec5` scoped artifacts, validated charts, and image provider boundary
  - `4b18b8f1` typed scoped SSE events for chat and artifacts
  - `c856360e` Remy web application
  - `80fb7810` web session, panel, and artifact tests
  - `3843b47d` memory record and artifact migration constraints test
  - the final documentation commit follows `3843b47d`
- Delivery to `origin/feat/remy-core` is performed only after the complete validation battery passes. Confirm the delivered remote tip with `git rev-parse origin/feat/remy-core`; never push application work to `main`.

## Requirement classification

| Requirement | Status | Verified reality and limits |
|---|---|---|
| Hermes vendored runtime and attribution | implemented | `src/core/` preserves the upstream layout needed for top-level Hermes imports, but it is intentionally stripped, not an unmodified upstream tree. `src/core/LICENSE`, `src/core/UPSTREAM.md`, and `NOTICE` remain intact. Compileall, import closure, CLI help, and gateway smoke checks pass. |
| Landing page preservation | implemented | `git diff origin/main...HEAD -- website` is empty; `origin/main` remains `84050d00`. |
| Authenticated identity and trust ranks | implemented | Bearer tokens resolve through active `Person` rows. Exactly one rank-0 owner is enforced by a partial unique index. Rank-1 users hold explicit, revocable, scoped grants. Rank-2 users have public chat only and cannot receive private memory, shares, or artifacts. |
| Fail-closed authorization and audit | implemented | Protected operations fail closed on missing/revoked identity, policy/audit/database/storage failure. Audit is append-only in ORM and database triggers. |
| Persistent approvals | implemented | Versioned migrations `0004`, `0007`, and `0009`; approval rows include exact action, resource, canonical JSON parameters, status, expiry, decision, consumption, reason, audit references, request ID, and conversation ID. Approve/deny are owner-only; self-approval is rejected for both decisions (after expiry check), requester capability is rechecked at consumption, and concurrent single-use consumption allows exactly one success. `GET /v1/approvals` is owner-only; `GET /v1/approvals/{id}` allows the owner or the original requester to inspect their own request. Because exactly one rank-0 owner exists and self-approval is forbidden, owner-initiated approval requests cannot be approved by another person; non-owner requests with existing capabilities are the working path. |
| Exact action authorization | implemented | `src/api/actions.py` registers `terminal.execute`, `external_message.send`, `file.write`, `file.delete`, and `public.publish`, each mapped to one existing capability with exact required parameters and deterministic canonical matching. `POST /v1/actions/authorize` never invents capabilities and never executes an action. |
| SQL memory records and memory agent | implemented | Migration `0010_memory_records.sql` creates `memory_records` with owner, conversation, source message/reference, structured value, type, importance, confidence, provenance, claim/review/state, timestamps, correction reference, reviewed timestamp, and dispute reason. Memory agent routes cover propose, get, commit, proposals, recent, archived, search, correct, dispute, archive, restore, soft-delete, and export. Scope and read/write authorization apply at the query boundary; writes record actor, owner, source, provenance, observation time, and conversation. Audit metadata is content-free. |
| Message memory lifecycle | implemented | Migrations `0005` and `0008` add message correction/archive/delete metadata and review state. List/search/summary/export hide deleted messages; archived messages are excluded by default and require authorized `include_archived=true`. |
| Bounded memory pruning | implemented | `src/memory/pruning.py` and `/v1/memory/agent/prune` plus `/prune/preview` provide dry-run, `max_records` (1-200), `time_limit_ms` (50-10000), bounded candidate queries, stop conditions, reason validation, content-free audit, and rollback. Destructive `delete` requires owner authorization; rank-1 and rank-2 destructive access is denied. Automatic/scheduled pruning is not wired. |
| Conversation sharing | implemented | Migrations `0006` and `0011` add owner-created, recipient-specific read/write shares with conversation scope, optional 60-second to one-year expiry, revocation, audit references, and a partial unique index for one active share per recipient. Recipients still need their own capability/grant; public users cannot receive private shares. Revocation/expiry and deleted conversations are enforced at the policy/query boundary for reads, lists, search, summaries, exports, and artifacts. |
| Structured artifacts | implemented | Migration `0012_artifacts.sql` adds owner/conversation-scoped artifacts for `chart`, `table`, `image`, `code`, `file`, `text`, and `markdown`. Routes create, list, get, export, fetch image content, retry failed images, delete, and stream progress. Payloads reject executable HTML/script/CSS and secret-like content. Delete and retry require both conversation write access and artifact ownership. Storage references are never returned to clients; `content_url` exists only for ready stored images. |
| Validated charts and graph rendering | implemented | Backend `src/api/charts.py` validates chart types `line`, `bar`, `area`, `scatter`, `pie`, `donut`, `table`; enforces series/point/row/column/payload/label limits; rejects non-finite values, mismatched lengths, dangerous URLs, HTML/script/CSS, and unknown theme tokens. Frontend `Chart.tsx` renders controlled SVG with accessible labels, theme tokens, and a table fallback. |
| Image provider boundary | implemented | `src/gateway/image_provider.py` is server-side only, validates prompt/input model/size/aspect ratio, reads credentials only from server settings, validates returned bytes and magic numbers (PNG/JPEG/WebP, 10 MB maximum), redacts provider errors, and stores real bytes under `artifact_storage_dir` scoped by person/conversation/artifact. Unconfigured or failed generation produces a failed artifact (`provider_not_configured`, `image_provider_error`, or `image_moderation_failed`) with no fake URL, storage reference, or completed artifact. Reference inputs are rejected because the configured provider path does not support them. |
| Live external provider calls | unverified | Chat and image provider boundaries are tested with mocks/fake providers; no live external model or image API call was verified because no credentials were configured. |
| Typed scoped SSE events | implemented | `src/api/sse.py`, `/v1/chat/stream`, and `/v1/artifacts/stream` emit typed events with authenticated person, conversation/session, request ID, and artifact ID where relevant. Failures emit terminal `error` or `artifact_failed` without a fabricated `done`. Tests cover event order, malformed payloads, scope isolation, provider failure, artifact failure, disconnect cancellation, and rollback. |
| Next.js web application | implemented | `src/web/` implements the App Router workspace: sidebar with search, new/rename/archive/restore/delete, per-session isolated messages/drafts/streaming/errors/abort/retry/approvals/memory/artifacts, safe Markdown renderer, code copy, controlled SVG charts plus table fallback, approvals/memory/artifact/settings panels, provider status, theme switching, mobile drawer, responsive CSS, and full-screen mobile context panel rules. Tests run in jsdom with Vitest. |
| Browser visual and end-to-end verification | unverified | The web app passed TypeScript, Vitest/jsdom tests, and production build, but was not manually inspected in a browser or exercised through live browser end-to-end flows in this validation pass. |
| Owner settings screen | implemented | The settings panel shows agent display name, theme, chat/image provider and model status, memory status, conversation preference, approval rules/count, session/security status, token entry without displaying stored secrets, and connector status. The agent display name and theme are stored in browser `localStorage`, not in backend profile storage. |
| Administration screens in the web app | missing | Backend owner administration routes and tests exist for people, profiles, ranks, grants/revocation, and explicit external identity links, but no web administration screens are built for them. |
| Discord, Telegram, and email connectors | placeholder | `src/connectors/discord.py` and `src/connectors/telegram.py` raise `NotImplementedError`; there is no email connector runtime. Settings honestly reports connectors as not configured. Connector metadata is never identity proof. |
| External identity linking and ingestion | partial | Owner administration API can create explicit `PersonExternalIdentity` links; connector identity ingestion and linking UI are not implemented. |
| Scheduled and bounded autonomous tasks | missing | `src/worker/celery_app.py` contains only the Celery app and a health-check task. No scheduler, task controls, limits, or autonomous execution loop exists. |
| VM execution | placeholder | `src/runtime/vm_bridge.py` defines a `VmBridge` protocol and an `IncusVmBridge` stub that raises `NotImplementedError`. No executor is wired and no host execution is hidden. |
| Sub-agents and self-improvement loops | missing | Delegation policy boundaries exist, but no production sub-agent executor or self-improvement loop is implemented. |
| PostgreSQL and pgvector validation | unverified | SQLite tests apply all 13 migration steps, verify constraints/foreign keys/cascades, and inspect PostgreSQL-compatible SQL shape and audit-guard DDL. No local PostgreSQL server or binary was available, and pgvector schema is not implemented. Do not treat SQLite or SQL-shape tests as live PostgreSQL validation. |

## Hermes vendoring and stripping status

- Hermes Agent is vendored at upstream commit `1b8780fa5f9c33c4315534287ebe7301d225acf9` under `src/core/`.
- The internal top-level package layout is preserved because Hermes imports modules such as `agent`, `gateway`, `tools`, `persistence`, `hermes_cli`, `hermes_platform`, `hermes_secret_port`, `pm`, `tui_gateway`, and `terminal_backends.docker` under `PYTHONPATH=src/core`.
- The vendored tree is intentionally stripped. Removed groups include apps, web, TUI, website, tests, JS tests, evals, contributors, nix, docker, and selected CI/desktop scripts. Do not describe `src/core/` as an unmodified Hermes tree.
- Hermes attribution and licensing remain intact at `src/core/LICENSE`, `src/core/UPSTREAM.md`, and `NOTICE`.

## Authorization, approvals, and actions

- Identity comes from deployment-configured bearer tokens mapped to subject IDs and active `Person` rows. Rank, revocation state, and rank-1 grants load from storage on each request.
- Exactly one rank-0 owner is enforced by the `people` rank check and the `uq_people_single_owner` partial unique index in `migrations/0003_single_owner.sql`.
- Policy boundaries in `src/api/policy.py` cover chat, memory read/write/collection, approvals, tools, terminal, files, calendar, code, external messages, delegation, profile administration, grant management, rank changes, identity management, and artifact operations.
- `PersistentApprovalService.approve` consumes one exact, unexpired, unconsumed approved row for the requester with a conditional `UPDATE ... RETURNING` inside the transaction, then records an approval audit event and rolls back if audit fails. Canonical parameter JSON uses sorted keys and compact separators; type, value, omission, action, resource, or requester changes do not match.
- Approval parameters reject secret-like keys and bearer/API-key patterns. Safe errors do not echo sensitive parameters.
- `src/api/actions.py` maps explicit action names to known capabilities and exact parameter sets. The legacy `kind` field only maps `terminal` and `external_message`; both action and kind together, unknown actions, and extra fields are rejected.

## Memory, pruning, and sharing

- Durable memory records live in `memory_records` (migration `0010`). Message-level review metadata from migration `0008` remains for message records; `0008_memory_records.sql` is not the memory-record table migration.
- `src/memory/agent.py` and `src/api/routes/memory_agent.py` implement propose, commit, get, proposals, recent, archived, search, correct, dispute, archive, restore, soft-delete, and export using the same principal and policy functions as chat. Queries filter by authorized conversation/owner scope before loading records.
- Recent vs archived tiers are explicit; soft-deleted records are excluded from reads, search, and export. Corrections create a correction reference and preserve provenance/audit history.
- Pruning runs through `MemoryPruningService.run` with bounded record/time limits, dry-run support, allowlisted operations (`suggest`, `archive`, `delete`), stop conditions, and content-free audit metadata. Delete requires the owner.
- Conversation shares bind conversation owner, recipient person, scope (`conversation`), read/write level, optional expiry, creation metadata, revocation metadata, and audit references. Revocation, expiry, recipient revocation, and conversation soft-delete are enforced before returning shared data, including search, summaries, exports, and artifacts.

## Artifacts, charts, images, and SSE

- Artifacts are conversation-scoped and soft-deleted. Reads, lists, exports, and image content require conversation read authorization; creates, retries, and deletes require write authorization. Retry and delete additionally require the authenticated actor to be the artifact owner and write a denied audit event when not.
- Image generation runs server-side. A `provider_not_configured` result stores a failed artifact with a stable message, no `storage_ref`, no `content_url`, and no file. A ready image is stored only after provider bytes pass size and magic-byte validation under `artifact_storage_dir/<person>/<conversation>/<artifact>.<ext>`. Storage references are omitted from API responses and audit metadata uses hashes/IDs only.
- SSE envelopes force `person_id`, `conversation_id`, `request_id`, and optional `artifact_id`. Chat provider failure emits `ready` then terminal `error` (`provider_not_configured` with no provider) and never emits `done`. Artifact failures emit terminal `artifact_failed` and no `done`. Client disconnects cancel provider streams and roll back pending artifacts.

## Web application

- `src/web/app/` contains the App Router entry, layout metadata, and responsive orange/gray brutalist styling.
- `src/web/components/` contains `RemyApp`, safe `Markdown`, controlled `Chart`, `ApprovalsPanel`, `MemoryPanel`, `ArtifactPanel`, and `SettingsPanel`.
- `src/web/lib/` contains typed API/SSE clients, error redaction, and per-session state types.
- Sessions keep messages, streaming/loading/error state, abort controllers, retry state, drafts, approvals, memory, and artifacts isolated by conversation ID. Local public chat sessions exist for principals without `memory:read`.
- `src/web/test/` contains Vitest/jsdom tests for API/SSE parsing, app/session behavior, approvals, memory lifecycle, charts/table fallback, images, and artifact isolation.
- Frontend commands: `npm test`, `npm run check`, `npm run build`.

## Migration status

The migration runner applies SQL files from `migrations/` in lexical order and installs the append-only audit trigger as reserved version `0002_audit_append_only` (not a SQL file). It never uses `create_all` for production schema creation.

Applied versions in order:

`0001_initial`, `0002_audit_append_only`, `0003_single_owner`, `0004_approvals`, `0005_memory_lifecycle`, `0006_conversation_shares`, `0007_approval_expiry`, `0008_memory_records`, `0009_approval_context`, `0010_memory_records`, `0011_share_expiry`, `0012_artifacts`, `0013_conversation_lifecycle`.

The SQLite smoke and test suite verify ordering, idempotence, rollback on forced failure, constraints, foreign keys, cascades, single-owner uniqueness, and PostgreSQL-compatible SQL shape. Live PostgreSQL application remains unverified.

## Validation results

| Check | Result |
|---|---|
| `PYTHONPATH=. .venv-remy/bin/python -m pytest -q` | 146 passed, 1664 deprecation warnings (aiosqlite Python 3.12 datetime adapter). |
| `.venv-remy/bin/ruff check src tests` | All checks passed. |
| `npm test` | 3 test files, 22 tests passed. |
| `npm run check` | TypeScript check passed. |
| `npm run build` | Next.js production build passed (static `/` page, 106 kB first load JS). |
| `git diff --check` | Passed. |
| Hermes compileall | `python3 -m compileall -q src/core` passed. |
| Hermes import closure | Passed for all twelve listed modules under `PYTHONPATH=src/core .venv-hermes314/bin/python`. |
| Hermes CLI help | `PYTHONPATH=src/core .venv-hermes314/bin/hermes --help`, `gateway --help`, `gateway run --help`, and `serve --help` all passed. |
| Migration smoke | Isolated temporary SQLite database: 13 migration steps applied in order, second run applied none, forced injected failing migration `0014_forced_failure.sql` rolled back with no false version or partial table, temporary database and injected migration cleaned up in `finally`, repository clean. |
| Gateway smoke | Temporary `HERMES_HOME`/`HOME`, strong temporary `API_SERVER_KEY`, gateway listener `127.0.0.1:18778`, API server `127.0.0.1:18779`, `gateway run --force --no-supervise`. Authenticated `GET /health` returned HTTP 200 `{"platform":"hermes-agent","status":"ok","version":"unknown"}`. Authenticated no-provider `POST /v1/chat/completions` returned HTTP 200 with `hermes.completed=false`, `hermes.failed=true`, `hermes.error_code="agent_error"` and `choices[0].finish_reason="error"`; X-Hermes-Completed was `false`. Gateway process, temporary files, and ports were cleaned up. |
| PostgreSQL | Unverified live. No PostgreSQL server or binary was available. Dialect-aware SQL-shape tests and SQLite constraint tests pass. |
| Repository hygiene | `website/` unchanged from `origin/main`; Hermes license, upstream, and NOTICE intact; no tracked credentials, virtual environments, keys, or temporary smoke databases; working tree clean after final commit. |

## Known failures and limitations

- Live PostgreSQL and pgvector behavior is unverified and pgvector schema/embedding search is not implemented.
- No live chat or image provider call was verified. Provider integrations are exercised through mocked/fake boundaries only.
- Web UI was validated by tests, TypeScript, and production build, not by manual browser or end-to-end browser automation.
- The web app does not persist the agent display name to backend profile storage; it is a browser-local setting.
- Web administration screens for people, profiles, ranks, grants, external identity links, and audit events are not built.
- With one rank-0 owner and mandatory self-approval rejection, owner-created approval requests cannot be decided; use non-owner requester flows with existing capabilities.
- The image provider boundary rejects reference inputs.
- No automatic pruning scheduler, connector runtimes, autonomous task runner, VM executor, sub-agent executor, or self-improvement loop exists.
- The Hermes gateway smoke verifies startup, authenticated health, and honest unconfigured-provider failure only; configured model execution and connector event loops are not verified.
