# Remy Hermes migration handoff

## Current phase

Remy is in the authorization, memory-boundary, and migration-hardening phase. The vendored Hermes backend under `src/core/` is preserved behind the stripped runtime layout, and the Remy platform code under `src/` enforces trust-ranked identity, scoped grants, append-only audit, persistent approvals, memory lifecycle operations, and explicit conversation sharing to the owner.

All paths in this handoff are relative to the repository root. Commands run from the repository root and do not require a machine-specific path.

The user-facing assistant is called "the agent" by default. Do not permanently identify its display name as Remy.

## Hermes vendoring and stripping status

- Hermes Agent is vendored at upstream commit `1b8780fa5f9c33c4315534287ebe7301d225acf9` under `src/core/`.
- Hermes's internal package layout is preserved because Hermes imports packages such as `agent`, `gateway`, `tools`, `persistence`, `hermes_cli`, `hermes_platform`, `hermes_secret_port`, `pm`, `tui_gateway`, and `terminal_backends.docker` as top-level modules under `PYTHONPATH=src/core`.
- The vendored tree was intentionally stripped. Removed groups include `src/core/apps/`, `src/core/web/`, `src/core/ui-tui/`, `src/core/website/`, `src/core/tests/`, `src/core/tests-js/`, `src/core/evals/`, `src/core/contributors/`, `src/core/nix/`, `src/core/docker/`, `src/core/scripts/ci/`, `src/core/scripts/code_health/`, and `src/core/scripts/desktop_rig/`. Do not describe `src/core/` as an unmodified Hermes tree.
- Runtime-sensitive packages and lazy-imported packaging/release scripts were retained.
- Hermes attribution and licensing remain intact at `src/core/LICENSE`, `src/core/UPSTREAM.md`, and `NOTICE`.
- The separate Astro landing page under `website/` is unchanged from `origin/main`.

## Authorization foundation

- Identity comes from deployment-configured bearer tokens mapped to subject IDs, then to active `Person` rows. Rank, revocation state, and rank-1 grants are loaded from storage.
- There is exactly one rank-0 owner, enforced by the `people` rank check and the `uq_people_single_owner` partial unique index in `migrations/0003_single_owner.sql`.
- Rank-2 public users have public chat only. Rank-1 users receive only explicitly granted, scoped, revocable capabilities and cannot hold owner-only capabilities.
- Every policy decision writes an append-only audit event. Audit storage failures fail closed. Missing or failing policy, grant, identity, or share storage denies the request.
- Reusable policy boundaries exist in `src/api/policy.py` for chat, memory read/write/collection, approvals, tools, terminal, files, calendar, code, external messages, delegation, profile administration, grant management, rank changes, and identity management.
- Domain mutations write domain audit events in the same transaction as the mutation. Audit failure rolls the mutation back.
- API errors are mapped to stable responses: validation/domain issues to 400, authentication to 401, policy/identity denial to 403, missing resources to 404, and unavailable approval/audit/memory/identity/database services to 503. Unexpected errors return a generic 500 without SQL, paths, stack traces, tokens, or private content.

## Approval implementation

- `migrations/0004_approvals.sql` adds the `approvals` table with status constraints, parameter JSON, expiry, decision, consumption, and indexes. `migrations/0007_approval_expiry.sql` adds `expired_at` and its index.
- `src/api/approvals.py` persists approval requests, validates parameters, canonicalizes JSON with sorted keys and compact separators, binds action, resource, and exact parameters, enforces expiry, and consumes approved requests atomically with a conditional `UPDATE ... RETURNING` in one transaction.
- Parameters are JSON-native and bounded. Secret-like keys and bearer/API-key patterns are rejected; approval request parameters and audit metadata do not contain secrets or bearer tokens.
- `POST /v1/approvals` creates a pending request owned by the authenticated requester.
- `GET /v1/approvals` and `POST /v1/approvals/{id}/approve|deny` are owner-only. Every decision is audited; expired approvals are also audited once and cannot be decided or consumed.
- `POST /v1/actions/authorize` accepts only `terminal` and `external_message` action kinds. It maps them to `terminal` and `external_message` capabilities, rejects unknown extra fields, requires exact target/channel/recipient and command/content hashes, and requires approval before returning authorization.
- `terminal.execute` and `external_message.send` require exact approved action, resource, and canonical parameters. Consumed, denied, expired, wrong-action, wrong-resource, changed-parameter, revoked-requester, demoted-requester, revoked-grant, public, and unentitled rank-1 requests are denied.
- An approval cannot grant a capability the requester does not already possess, cannot authorize owner-only administration for a non-owner, and cannot change rank or grants.
- Because exactly one rank-0 owner exists, the owner may request and decide owner-gated actions. Non-owners cannot list or decide approvals.

## Memory lifecycle implementation

- `migrations/0005_memory_lifecycle.sql` adds `edited_at`, `deleted_at`, and `archived_at` columns and indexes to `messages`.
- `src/memory/service.py` and `src/api/routes/memory.py` support message correction (`PATCH`), soft deletion (`DELETE`), archive, and restore routes.
- Correction updates content/provenance/source while preserving actor, observed time, and the original append audit event. Correction audit metadata stores before/after content SHA-256 hashes and previous/new provenance metadata without plaintext content.
- Soft-deleted messages are excluded from list, search, summary, export, and counts. Restore is only for archived messages; deleted messages cannot be restored through the lifecycle API.
- Archived messages are excluded by default from list, search, summary, and export. `include_archived=true` is supported on list, search, and export and is checked after normal authorization, so it cannot bypass access control.
- Owners can modify messages in conversations they own or receive through an explicit write share. Rank-1 users need an exact conversation grant and can modify only messages they authored. Public users and cross-conversation requests are denied.
- Lifecycle mutations are audited with content-free metadata and roll back when audit fails. Storage failures fail closed.

## Conversation-sharing implementation

- `migrations/0006_conversation_shares.sql` adds `conversation_shares` with read/write access checks, revocation fields, audit references, foreign keys, and a partial unique index that allows one active share per conversation and recipient.
- `POST /v1/memory/conversations/{id}/shares` lets the conversation owner with a matching `memory:write` grant create a read or write share for the active rank-0 owner. A user cannot share a conversation they do not own or lack access to. Public users cannot create or receive private shares. The owner cannot create a share for an owned conversation to the same owner.
- Shares are from the conversation owner to the owner, do not expire automatically, and remain until share revocation, creator demotion to rank 2, creator identity revocation, or conversation deletion. The recipient currently permitted is only the active rank-0 owner.
- `POST /v1/memory/conversations/{id}/shares/{share_id}/revoke` revokes a share immediately. Share creation and revocation are audited atomically with the mutation; audit failure rolls back the change.
- Owner access to a shared conversation is enforced at the policy and query boundary for direct reads, lists, search, summaries, and exports. Revocation takes effect on the next request. Creator demotion and person revocation also auto-revoke shares with audit records.
- Sharing grants only memory read/write access to that exact conversation. It does not grant profile, grant, terminal, file, calendar, code, external-message, or rank capabilities. A delegated public principal cannot use a share to read shared memory.

## Tests and validation results

| Check | Result |
|---|---|
| `PYTHONPATH=. .venv-remy/bin/python -m pytest -q` | 103 passed. Existing aiosqlite/pytest asyncio deprecation warnings remain. |
| `.venv-remy/bin/ruff check src tests` | All checks passed. |
| `git diff --check` | Passed. |
| `python3 -m compileall -q src/core` | Passed. |
| Hermes import closure | Passed for all twelve modules: `hermes_constants`, `run_agent`, `agent`, `tools`, `gateway`, `persistence`, `hermes_cli`, `hermes_platform`, `hermes_secret_port`, `pm`, `tui_gateway`, `terminal_backends.docker`. |
| Hermes CLI help | `.venv-hermes314/bin/hermes` is not installed in the ignored environment, so checks used `PYTHONPATH=src/core .venv-hermes314/bin/python -m hermes_cli.main` for `--help`, `gateway --help`, `gateway run --help`, and `serve --help`. All passed. |
| Migration CLI smoke | Applied `0001_initial`, `0002_audit_append_only`, `0003_single_owner`, `0004_approvals`, `0005_memory_lifecycle`, `0006_conversation_shares`, and `0007_approval_expiry` in order to a temporary SQLite database; second run applied none; deliberate migration failure rolled back without a partial table or recorded version; temporary database deleted. |
| Hermes gateway smoke | Passed with a fresh temporary `HERMES_HOME` and `HOME`, a temporary strong `API_SERVER_KEY`, gateway listener `127.0.0.1:18778`, API server `127.0.0.1:18779`, and `gateway run --force --no-supervise`. Authenticated `GET /health` returned HTTP 200 with `{"status":"ok","platform":"hermes-agent","version":"unknown"}`. Authenticated `POST /v1/chat/completions` returned HTTP 200 with `hermes.completed=false`, `hermes.failed=true`, and `hermes.error_code="agent_error"` because no provider was configured. Temporary files and processes were cleaned up. |
| Repository hygiene | `website/` unchanged from `origin/main`; `src/core/LICENSE`, `src/core/UPSTREAM.md`, and `NOTICE` intact; no credentials, virtual environments, keys, or temporary smoke databases tracked; working tree clean after the final commit. |

Additional focused tests cover:

- Approval exact action/resource/parameter binding, canonical JSON key order and whitespace, type/case/omission mismatches, secret parameter rejection, extra-field rejection, missing approval, denial, expiry audit, single-use replay, concurrent consumption with exactly one success, requester/grant revocation, demotion, public and rank-1 denial, owner-only decisions, audit-failure rollback, and approval storage outage.
- Memory correction with audit hashes, rank-1 exact-grant and authorship rules, public and cross-conversation denial, grant revocation after an earlier authorized operation, deletion hiding from list/search/summary/export/counts, archive/restore, archived defaults and `include_archived`, audit-failure rollback, and database outage.
- Conversation share ownership, duplicate active share rejection, immediate revocation, creator demotion and person revocation auto-revocation, delegation denial, search/summary/export enforcement, and audit-failure rollback for creation and revocation.
- Migration ordering, idempotence, partial-failure rollback, single-owner uniqueness, approval and share constraints/foreign keys, active-share partial uniqueness, conversation cascade, lifecycle columns/indexes, PostgreSQL-compatible SQL shape, and append-only audit guards.

## Remaining limitations

- Live PostgreSQL execution remains unverified. No local `psql`, `pg_isready`, or `postgres` binary was available, and the previously configured local PostgreSQL server rejected the default credentials. Do not treat SQLite migration tests or SQL-shape tests as live PostgreSQL validation. Run the migrations and append-only trigger against an isolated real PostgreSQL instance before production use.
- Real Discord and Telegram bot runtimes are not wired. `src/connectors/discord.py` and `src/connectors/telegram.py` remain stubs, and connector credentials, event loops, and identity ingestion are not implemented.
- Full connector identity ingestion is not implemented. Only explicit owner-created `PersonExternalIdentity` links exist.
- Production sub-agent execution is not implemented. Delegation policy boundaries exist, but `src/runtime/vm_bridge.py` remains a stub and no executor is wired.
- Production VM orchestration is not implemented.
- Memory pruning and archival automation are not implemented. Lifecycle operations are explicit authorized API actions only.
- The Hermes gateway smoke verifies startup, authenticated health, and the honest unconfigured-provider failure. It does not validate a configured model provider, real connector event loops, or autonomous task execution.
