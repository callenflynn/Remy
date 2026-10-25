# Development

## Workspace setup

```sh
git clone https://github.com/callenflynn/Remy.git
cd Remy
cargo build --release
./target/release/remy doctor
```

Stable Rust toolchain. No other prerequisites for the default build.

## Commands

```sh
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
cargo build --release
./target/release/remy doctor
```

Record measured numbers in release notes — never claim unverified ones.
See the repo's `docs/development.md` for the latest measured baseline
(binary size, startup, idle RSS, vault index timings).

## Crate structure

| Crate | Role |
|---|---|
| `remy-core` | Engine, agent loop, conversations, shutdown, supervisor |
| `remy-store` | SQLite (FTS5), migrations |
| `remy-providers` | OpenAI-compatible + Anthropic adapters, routing/fallback |
| `remy-compression` | Token estimation, threshold trigger, summaries |
| `remy-memory` | Vault, graph index, retrieval, learning, consolidation |
| `remy-security` | Central gate, approval queue (fail closed) |
| `remy-tools` | fs/terminal/productivity tools, timeouts, checkpoints |
| `remy-skills` | agentskills.io discovery/activation/creation |
| `remy-subagents` | Bounded concurrent delegation |
| `remy-messaging` | Discord gateway, approved-user filtering |
| `remy-mcp` | stdio + HTTP MCP clients |
| `remy-browser` | Chromium CDP automation |
| `remy-scheduler` | One-time/recurring jobs |
| `remy-tui` / `remy-gui` | Same-engine interfaces (Iced renderer for display builds) |
| `remy-update` | Stable/nightly channels |
| `remy-orchestration` | Runs/tasks, DAG planner, coordinator, budgets, analytics |
| `remy-cli` | The `remy` binary |

## Adding a provider adapter

Implement the adapter interface in `remy-providers` (request/response
mapping, tool-call parsing, usage extraction, error classification,
streaming where the protocol supports it), register it in the provider
catalog with endpoint defaults and key-variable name, and cover it with
mock-server tests: parsing, tool calls, usage accounting, error
redaction, streaming behavior. Never infer capabilities from display names.

## Adding a tool

Register in `remy-tools` with accurate `needs_approval` metadata, route
execution through the central gate, add timeout + output bounds + secret
redaction, and add an adversarial test proving it cannot execute without
valid approval.

## Website and docs

```sh
cd website
npm install
npm run dev          # local preview (marketing pages)
npm run docs:build   # generate docs HTML from docs/wiki-src
npm run build        # docs + production build
npm run check        # type check + output verification
```

See `website/README.md` for the full workflow including deployment.

## Contribution workflow

Open an issue describing the change, keep PRs focused, ensure `fmt`,
`clippy -D warnings`, and the workspace test suite pass. Security,
user-data preservation, and recoverability outrank convenience in review.
