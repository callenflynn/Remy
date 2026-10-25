# Interfaces

CLI, TUI, and GUI are clients of the same engine — same provider config,
conversation store, tool registry, approval queue, usage pipeline, memory,
and lifecycle.

## CLI

```sh
remy chat                 # terminal chat
remy gui                  # native desktop app
remy setup                # provider/model/auth wizard
remy doctor               # validate everything
remy dashboard [--provider P] [--from DATE] [--to DATE]
remy version              # version, channel, commit, install root
remy update check|install|rollback|repair|status
remy orchestrate status|enable|disable
remy route <text>         # explain a routing decision
remy learn list           # inspect learned lessons
remy plugins list|validate
remy identity ["New Name"]
```

`remy dashboard` prints real persisted usage — tokens, requests, costs,
latency, heatmap, per-model breakdown — or an explicit empty state. No
numbers are fabricated; unmeasured values are labeled estimated or
unavailable.

## TUI chat

Full-screen terminal interface: scrollable transcript, multiline input,
genuine streaming where the adapter supports it (otherwise a clear
non-streaming state), visible provider/model/request status, pending
approvals resolved with approve/deny, conversation management, model
switching, compression status, and slash-command help (`/help`).

Slash commands (21): `/new /list /switch /rename /delete /history
/search /model /provider /usage /compress /compression /memory /skills
/agents /jobs /connections /approvals /rollback /stop /help`.

## GUI

Native desktop app (Iced renderer). It opens on the **analytics
dashboard**: tokens, requests, costs, latency, success/failure totals,
provider/model breakdowns, a GitHub-style activity heatmap, usage trends,
recent runs and conversations — with date/provider/model filters. Every
chart reads persisted usage events; empty history shows an empty state,
never placeholder numbers.

Other views: chats, runs/tasks/agents, approvals (approve/deny against
the real queue), memory, skills/plugins, scheduled jobs, provider/model
settings, budgets, general settings, updates. No fake buttons. Every
action calls the engine.
