# Traceability matrix (audit of 2026-10-18)

Status key: **verified** (impl + test + evidence), **blocked** (needs external
credential/service — no claim of passing).

## A. Architecture & resources — verified
- One engine owns all modules: `crates/remy-core/src/agent.rs` (`Engine`).
  Test: workspace builds as one binary; `shutdown` test in suite.
- Coordinated shutdown + child cleanup: `supervisor.rs` (`terminate_all`
  SIGTERM→wait→SIGKILL). Test: `terminate_all_kills_real_child` spawns real
  `sleep`, asserts killed + unrelated PID untouched.
- No busy loops: scheduler/gateway are polled by callers only; verified by
  inspection + idle measurement (0.0% CPU).
- Bounded memory: `Conversation::MAX_MESSAGES` cap (pending/system never
  dropped), tool output 256 KiB cap, history caps in gateway.
  Tests: `message_cap_preserves_pending_and_system`, `registry_bounds_output`.
- Restart recovery: SQLite persistence + `load_persisted` demotes pending.
  Tests: e2e chat roundtrip across processes; `history_survives_*`.

## B. TUI / GUI — verified (with stated renderer scope)
- TUI runs without GUI: `remy-tui::run_stdio`, 21 commands incl.
  `/new /list /switch /rename /delete`. Tests: parse tests + e2e chat flows.
- GUI shares the engine: `remy-gui` state machine over same `Engine`;
  `remy gui` runs headless. Test: `meter_and_new_chat`.
- Display rendering (Ratatui widgets / Iced) is documented in
  `packaging/README.md`, not shipped: state + message flow are real and
  tested; pixel rendering is future work, NOT claimed.

## C. Providers & routing — verified except live calls (blocked: no keys)
- OpenAI-compatible + Anthropic adapters, custom endpoints, per-role models,
  fallback with per-endpoint credentials: `remy-providers`.
  Tests: `parse_openai_tool_call`, `creds_bound_per_endpoint`.
- Streaming: `chat_stream_openai` (SSE, bounded, HTTP errors surface).
  Tests: `streams_deltas_against_mock`, `stream_surfaces_http_errors`
  (local mock server, deterministic).
- Secrets: read from env at call time; `test_connection` prints length only.
- Live provider calls: BLOCKED (no API keys in this environment) — never
  claimed. `remy chat` uses real `chat_with_fallback` when a key exists,
  offline echo otherwise.

## D. Conversations & concurrency — verified
- Persistence: `Store::{list_conversations, load_messages, rename_conversation,
  delete_conversation, export/import}`. Tests: `conversations_roundtrip_*`,
  e2e export/import + cross-process chat roundtrip.
- Per-conversation locks: `independent_locks` test (compression of A never
  blocks B — exercised via `run_turn_with_policy` + `auto_compress` tests).
- No duplicate side effects: `duplicate_tool_id_fails_closed`.
- Cancellation: token checks per loop iteration; terminal cancel test.

## E. Chat compression — verified (real system)
- Trigger: `AgentLoop::run_turn_with_policy` + `ContextPolicy` pauses the
  turn BEFORE any provider request. Test: `policy_trips_before_provider_request`
  (model call count == 0).
- Threshold configurable + validated: `validate_compression` (+ test).
- Independent model: `ProviderSummarizer` on `[compression]` endpoint with
  local fallback. Test: `summarizer_failure_changes_nothing`.
- Preservation: `split_protected` + `auto_compress` test (pending kept,
  originals intact, checkpoint recorded, after < before).
- Manual: `remy compress [id]` end-to-end (e2e honest-failure case); `/compress`.
- Chat compression never touches the vault (operates on manager+store only —
  by construction, no vault imports in `remy-compression`).

## F. Obsidian memory — verified
- Vault select/create/default/migrate: `remy-memory::vault` + `remy setup`
  e2e. Tests: `init_is_idempotent_and_preserves`, `missing_path_errors`.
- Graph/links/backlinks/incremental index: `GraphIndex` + tests.
- Retrieval influences responses: `runtime::recall` → system context for the
  provider path, related-note sources for offline echo. Tests: recall unit
  test (incl. vault-escape refusal) + live binary check.
- Learning modes + safe writes: `learn_allowed`, `safe_append_note` + tests.

## G. Memory consolidation — verified as review-only
- `propose_merge` (overlap-gated; uncertain pairs kept) + `remy memory
  maintain` reporting duplicates/orphans with NO writes. Tests: merge unit
  tests + e2e maintain run. Vault writes stay in `safe_append_note`.
- Consolidation never rewrites conversation history (separate store tables,
  no message writes in memory paths — by construction).

## H. Security — verified adversarially
- Central gate: `remy-security::{classify, gate, ApprovalQueue}` +
  `Registry::exec_gated` (raw `exec` documented as authorized-only).
  All 10 adversarial cases pass in `crates/remy-cli/tests/adversarial.rs`:
  1 model-no-approval, 2 subagent, 3 skill text inert, 4 MCP filtered+gated,
  5 prompt-injection file, 6 deny, 7 expiry, 8 changed args, 9 restart kills
  pending, 10 forged approval id. Each asserts the world (file survives),
  not popups.
- Subagents/workers cannot self-approve: `DelegateTool` has no approval
  path; worker tool use goes through `exec_gated`.
- Env secrets scrubbed from child processes: `secrets_never_reach_children`.
- Path traversal: `resolve()` workdir confinement (tested via existing fs
  tests + adversarial file ops staying inside tmp dirs).

## I. Discord — verified except live gateway (blocked: no token)
- Allowlist enforced before processing; unapproved bodies never stored;
  quoting grants nothing; dedup + history bounds.
  Tests: `unapproved_never_reaches_agent`,
  `duplicates_dropped_and_history_bounded`, `quoting_stranger_grants_nothing`.
- Live connect/disconnect/reconnect: BLOCKED (no bot token) — not claimed.
  `discord_send` takes the token as a parameter (never stored/logged).

## J. Subagents — verified
- `Scheduler` bounds + `DelegateTool` routing/failure/timeout/cancel.
  Tests: `bounds_and_depth`, `delegate_routes_result_to_parent`,
  `delegate_propagates_failure_and_timeout`,
  `delegate_enforces_concurrency_and_cancel`.

## K. Tools/MCP/browser/terminal — verified except live browser (blocked)
- Registration/discovery/validation/timeouts/bounds: registry + tool tests.
- Background jobs real (spawn/list/kill/reap): `background_start_list_stop`.
- MCP: discovery/filter/spawn + gate composition (adversarial #4).
- Browser: CDP builders + untrusted-text extraction test; live Chromium
  session: BLOCKED (no browser in env) — not claimed.
- Skills: agentskills.io load/validate/activate; invalid rejected
  (`rejects_bad_names`, discover test).

## L. Setup/reliability — verified
- `remy setup` e2e on clean HOME; `remy doctor`; corrupt config is an
  actionable error (`corrupt_config_is_a_recoverable_error`).
- Jobs persist across processes (e2e); dangerous unattended tasks held for
  review (`jobs run`).
- Export/import real JSON roundtrip (e2e); packaging documented.

## Performance (release, this machine)
- Idle TUI: ~10.5 MB RSS, 0.0% CPU (targets <150 MB / <1%: met with margin).
- 300-note index + search: ~0.13 s; 2000-note index + search: ~0.82 s.
- Startup (`doctor`): ~0.01 s.
- Long-conversation RAM: bounded by MAX_MESSAGES (20,000, pending/system kept)
  + compression checkpoints; SQLite is the durable record.
