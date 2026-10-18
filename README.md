# Remy — Rust-native personal AI agent

One engine, two interfaces (TUI + GUI), Obsidian-first memory, automatic
conversation compression with an independently-configurable model, mandatory
approval-gated tools, subagents, skills (agentskills.io), Discord with
approved-user list, MCP, browser automation, scheduled jobs.

## Quick start

```sh
cargo build --release
./target/release/remy setup     # wizard: agent name, provider, vault, compression model, Discord
./target/release/remy chat      # TUI
./target/release/remy gui       # GUI state (Iced renderer, see docs)
./target/release/remy doctor    # validate everything
```

Config: `~/.config/remy/config.toml` (TOML, no secrets).
Secrets: env vars (`OPENAI_API_KEY`, `REMY_DISCORD_TOKEN`, ...) or OS keychain.
Default vault: `~/Documents/Remy Vault/`.
DB: `~/.local/share/remy/remy.sqlite3`.

## Layout

- `crates/remy-core` — Engine (single lifecycle), agent loop, conversations, shutdown, child supervisor
- `crates/remy-store` — SQLite (FTS5), migrations, no secrets in rows
- `crates/remy-providers` — OpenAI-compatible + Anthropic adapter, routing/fallback
- `crates/remy-compression` — token estimation, threshold trigger, structured summaries, fallback
- `crates/remy-memory` — vault, graph index, retrieval, learning loop, consolidation
- `crates/remy-security` — centralized gate, approval queue (fail closed)
- `crates/remy-tools` — fs/terminal/productivity tools with timeouts + checkpoints
- `crates/remy-skills` — agentskills.io discovery/activation/creation
- `crates/remy-subagents` — bounded concurrent delegation
- `crates/remy-messaging` — Discord gateway, approved-user filtering
- `crates/remy-mcp` — stdio + HTTP MCP clients
- `crates/remy-browser` — Chromium CDP automation
- `crates/remy-scheduler` — one-time/recurring jobs
- `crates/remy-tui` / `remy-gui` — same-engine interfaces (GUI is a native Iced renderer)
- `crates/remy-update` — Stable/Nightly GitHub update channels (see `docs/updates.md`)
- `crates/remy-orchestration` — runs/tasks, planner DAG, coordinator (default OFF), routing (default OFF), budgets, analytics, hybrid memory, learning, plugins, checkpoints
- `crates/remy-cli` — `remy` binary (`dashboard`, `route`, `orchestrate`, `learn`, `plugins`, `recover`)
- `docs/` — architecture, configuration, security, memory, compression, development
