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
- Background jobs real (spawn/list/kill/reap): `background_start_list_stop`;
  job table is now backend-owned and shared across turns (was: per-turn
  table dropped its children as orphans) with shutdown kill-all at the
  TerminateChildren phase: `shared_jobs_survive_across_registries`.
- MCP: discovery/filter/spawn + gate composition (adversarial #4).
- Browser: real CDP transport (id correlation, events, timeouts) +
  untrusted-text extraction + gated tool set registered ONLY when
  `[browser] cdp_url` connects (`all_tools_register_against_mock_cdp`);
  live Chromium session: BLOCKED (no browser in env) — not claimed.
- Skills: agentskills.io load/validate/activate; invalid rejected
  (`rejects_bad_names`, discover test).

## L. Setup/reliability — verified
- `remy setup` e2e on clean HOME; `remy doctor`; corrupt config is an
  actionable error (`corrupt_config_is_a_recoverable_error`); sparse
  tables keep per-key defaults instead of failing the file
  (`partial_tables_keep_their_defaults` — previously a partial `[update]`
  (or any) section silently reset the ENTIRE config to defaults).
- Jobs persist across processes (e2e); dangerous unattended tasks held for
  review (`jobs run`).
- Export/import real JSON roundtrip (e2e); packaging documented.

## M. Updates (Stable/Nightly) — verified except live GitHub (blocked: no network fixtures beyond mocks)
- Separate selection logic: stable reads releases (prerelease flag AND tag
  shape filtered; nightly must use the commits API — enforced by bail).
  Tests: `newer_stable_detected_prereleases_skipped`, `stable_tag_filter`,
  `nightly_tracks_head_commit_not_releases` (mock repo+commits API: SHA,
  date, message display; up-to-date by full/short SHA; empty list and rate
  limits are errors, never “up to date”).
- Channel management: `remy update channel|check|install|status`;
  transitions via `base_transition` (nightly↔stable downgrade detection).
  Tests: `transitions_compare_base_versions`, `channel_parse_roundtrip`,
  `nightly_label_embeds_short_sha`, config roundtrip
  (`update_channel_defaults_stable_manual_install`).
- Safety: checksum-gated raw-binary install with stage→health→atomic
  replace→verify→rollback (tests: verify-then-replace, mismatch keeps old
  binary, missing checksum fails closed); nightly pins the exact SHA
  (remote-moved aborts), refuses dirty trees incl. untracked files, rolls
  back the commit on build failure (`nightly_build_failure_rolls_back_commit`
  on a real clone, `nightly_install_refuses_untracked_files`).
- Hooks: `remy doctor` updates line, GUI settings channel buttons +
  downgrade confirm + check button (`channel_switch_stages_downgrade_until_confirmed`,
  `gui_engine_channel_switch_persists`), 24h auto-check with install OFF
  by default. Release workflow ships `remy-<arch>-<os>` + `.sha256`
  (`.github/workflows/release.yml`, raw binaries only).
- Live end-to-end (2026-10-18, local mock GitHub API + real `remy`
  binary): `update check` found v0.2.0 while ignoring v0.3.0-beta;
  `update install --yes` verified checksum, staged, health-checked,
  atomically replaced, and cleaned the backup (binary reported 0.2.0);
  corrupted asset refused with the binary untouched; nightly `check`
  displayed SHA/date/message and channel switching showed the right
  transitions. True api.github.com traffic: BLOCKED (no network) —
  never claimed. Nightly binary artifacts + artifact signatures: future
  work (updater refuses archives; documented in `docs/updates.md`).

## N. Orchestration, routing, budgets, dashboard, hybrid memory, learning, plugins, recovery — verified
- Shared state: `remy-orchestration::state` (Run/Task with validated
  Pending/Ready/Running/Succeeded/Failed/Blocked/Cancelled/AwaitingApproval)
  + `remy-store` runs/tasks/checkpoints/usage_events/learned/lessons/plugins
  tables with CAS updates (no silent overwrite). Tests: state transitions,
  store roundtrips.
- Planner: DAG validation rejects cycles/unknown deps/size; ready() never
  returns dependents early; bounded retries with backoff; replan preserves
  succeeded evidence; cancellation stops scheduling. Tests: planner unit tests.
- Coordinator (default OFF): independent tasks run concurrently up to
  max_parallel; evidence required ("done" rejected); budgets enforced;
  cancellation propagates. Tests: disabled_spawns_nothing,
  independent_run_concurrently, evidence_required, cancellation_stops.
- Routing (default OFF): default model + per-category rules with priorities;
  OFF always uses default; ON classifies and records reason; ineligible
  rules fall back with explanation; missing creds are actionable errors;
  bounded failover never retries after side effects. Tests: routing unit tests.
  `remy route <text>` shows provider/model/reason.
- Budgets/usage: one row per request (no double-count); estimated costs
  labeled; hard limits deny new work; retries/subagents count toward parent.
  Dashboard totals match fixtures. Tests: budgets + analytics aggregation.
- Dashboard: `remy dashboard` + GUI settings page show real persisted usage
  (tokens/cost/requests, heatmap, series, recent convs/runs); empty history
  renders "no usage yet" (no fabricated numbers); filters change queries.
  Tests: heatmap buckets, fill_range empty days, filters_change_results.
- Hybrid memory: keyword (0.35) + TF-IDF (0.25) + graph (0.15) + recency
  (0.10) + confidence (0.15), verified +0.2 floor; deterministic, bounded,
  deduped, provenance strings. Works without embeddings (keyword fallback).
  Tests: hybrid unit tests.
- Learning: observed outcomes separate from lessons; verified success needs
  evidence; >=3 verified before suggestion; lessons start disabled;
  inspect/disable/delete/revert; identical failures deduped; never changes
  default model/assignments/permissions. Tests: learning unit tests.
- Plugins: manifest validation rejects bad names/versions/traversal/deps;
  risky capabilities flagged but still gated at runtime; install confined to
  root/name; remove deletes only the plugin dir. Tests: plugin unit tests.
- Checkpoints: versioned JSON with tasks/artifacts/routing/budgets/approvals/
  idempotency keys; corrupt/incompatible fails safe preserving last valid;
  resume skips verified, confirms unverifiable side effects. Tests:
  checkpoint roundtrip + corrupt_fails_safe. `remy recover list|show|resume`.
- Config: `[orchestration]` enabled=false, `[routing]` auto_routing=false
  verified by `orchestration_and_routing_default_off`; old configs migrate
  without loss.
- Security: coordinator workers use gated tools only (no self-approval);
  plugin perms enforced at execution; budgets apply to retries/subagents;
  shell prefix attacks still blocked by central gate; credentials never in
  logs/dashboard (env names only).

## Performance (release, this machine)
- Idle TUI: ~10.5 MB RSS, 0.0% CPU (targets <150 MB / <1%: met with margin).
- 300-note index + search: ~0.13 s; 2000-note index + search: ~0.82 s.
- Startup (`doctor`): ~0.01 s.
- Long-conversation RAM: bounded by MAX_MESSAGES (20,000, pending/system kept)
  + compression checkpoints; SQLite is the durable record.
