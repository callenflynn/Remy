# Configuration

`remy setup` writes everything; this page explains where it lands and what
you can tune by hand. Config is TOML and never holds secrets — keys come
from the environment (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`REMY_DISCORD_TOKEN`, ...) or the OS credential store.

## Locations

| What | Installed layout | Source-checkout layout |
|---|---|---|
| Config | `~/remy/config/config.toml` | `~/.config/remy/config.toml` |
| Database | `~/remy/data/remy.sqlite3` | `~/.local/share/remy/remy.sqlite3` |
| Vault | `~/Documents/Remy Vault/` (both) | `~/Documents/Remy Vault/` (both) |

The binary uses the `~/remy` layout only when it runs from inside one
(spotted via `manifest.json`, or forced with `REMY_HOME`). You don’t
need every key: anything missing falls back to its default, and only
TOML with broken syntax is an error.

## Model roles

Separate provider/model/timeout/retries/fallback for each role: `main`,
`subagent`, `compression` (independent), `memory`, `embeddings`, `vision`,
`transcription`, `tts`.

## Compression

`enabled`, `threshold_tokens` (default 40000), `warning_tokens`,
`target_tokens`, `protected_recent` (10), `reserve_output` (4000),
compression model+provider, `show_summary_in_chat`. `remy doctor` warns
when threshold+reserve exceeds the context window or target exceeds
threshold.

## Agent identity

`agent_name` (default `"Remy"`): your assistant's own name, asked once at
first launch and stored durably. `remy identity` shows the name plus the
exact system block the agent receives; `remy identity "New Name"` renames
(trimmed, non-empty, single line, max 48 chars; future conversations only).

## Orchestration and routing (default OFF)

```toml
[orchestration]
enabled = false
max_parallel = 4
max_tasks = 32
max_retries = 2
max_replans = 3

[routing]
auto_routing = false
```

`remy orchestrate status|enable|disable`. `remy route <text>` explains a
routing decision and its reason. See [Orchestration](orchestration.md).

## Budgets

```toml
[budgets]
run_max_cents = 0
conversation_max_cents = 0
agent_max_cents = 0
request_max_cents = 0
```

`0` = unlimited. Retries, subagents, and replans all spend from the
same parent budget, and once it’s gone, no new expensive work starts.
Costs stay estimated until a pricing table exists — until then,
enforcement assumes the worst.

## Updates, browser, learning, plugins

- `[update]`: `channel` (`stable`/`nightly`), `repo`, `auto_check`
  (default true, check-only, at most once/24h), `auto_install` (default
  false, verified stable upgrades only).
- `[browser]`: `cdp_url` (empty = disabled). Browser tools register only
  with a configured endpoint that connects.
- `[learning]`: `enabled` (true), `auto_apply` (false — lessons start
  disabled, require explicit enable).
- `[plugins]`: `dirs`, `require_approval_for_risky` (true).

## Migration and backup

`remy setup` reruns preserve vault, compression, Discord, and all
non-provider settings. Back up `config.toml` and `remy.sqlite3` before
hand-editing; restore by copying them back — no import step needed.
