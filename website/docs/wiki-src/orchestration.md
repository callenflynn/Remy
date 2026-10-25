# Orchestration

Multi-agent task execution exists, works, and is **off by default**.

## Enabling

```sh
remy orchestrate status
remy orchestrate enable
remy orchestrate disable
```

When disabled (the default), new chats use the normal single-agent path —
no swarm is spawned at startup, ever. Automatic model routing is
separately off by default (`[routing] auto_routing = false`); ordinary
chats then use the `[main]` provider/model with no substitution.

## How a run works

1. Your goal → planner → validated dependency graph (DAG).
2. Run/task state persisted to SQLite.
3. Coordinator dispatches ready tasks; independent tasks overlap up to
   `max_parallel` (default 4).
4. Each task executes provider-backed through the agent loop with
   security-gated tools.
5. Results collected with evidence; verification before marking done.
6. Usage and budget accounting per task; checkpoints persisted.
7. Final user-visible response with what ran and what it cost.

## Guarantees

- Tasks never run before prerequisites succeed.
- Cancellation, timeouts, approvals, and budgets propagate to workers.
- Retry counts, execution time, and replans are bounded
  (`max_retries` 2, `max_replans` 3, `max_tasks` 32) — permanent
  authorization/configuration failures are not retried.
- Completed work survives replanning; conflicting concurrent writes use
  compare-and-swap, never silent overwrite.
- Recovery resumes from checkpoints; non-idempotent external side effects
  are confirmed, never blindly replayed.

## Routing (when enabled)

Per-category provider/model rules (coding, review, writing, docs,
research, planning, verification), inspectable via `remy route <text>`,
bounded by budgets and failover limits. Manual selections take
precedence; every actual provider/model choice is recorded.

## Planned, not present

Treat anything not listed here or in `remy orchestrate --help` as
planned. The coordinator, budgets, checkpoints, and recovery above are
implemented and tested; exotic scheduling policies are not claimed.
