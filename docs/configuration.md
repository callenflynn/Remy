# Configuration

`~/.config/remy/config.toml` (TOML). No secrets in config — keys come from
env (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `REMY_DISCORD_TOKEN`, ...) or the
OS credential store. `remy setup` writes everything else.

Separate roles, each with provider/model/timeout/retries/fallback:
main, subagent, compression (independent!), memory, embeddings, vision,
transcription, TTS.

Compression controls: enabled, threshold_tokens (default 40000),
warning_tokens, target_tokens, protected_recent (10), reserve_output (4000),
compression model+provider, show_summary_in_chat. `remy doctor` warns when
threshold+reserve >= context window or target >= threshold.

Update channel (`[update]`): channel (`stable` default, or `nightly`),
repo (`owner/name`), auto_check (default true: status refresh at most
once/24h on startup, check only), auto_install (default false: background
install of verified stable upgrades). See `docs/updates.md`.

Browser automation (`[browser]`): `cdp_url` (WebSocket debugger URL,
empty by default = disabled). Only with a configured endpoint that
connects are the approval-gated `browser_*` tools registered.

Partial tables are fine: any missing key in any section falls back to
its default instead of failing the whole file (only syntactically
corrupt TOML is an error).

Agent identity (`agent_name`, default `"Remy"`): your assistant's own
name, asked once at first launch (`remy setup`, TUI, or GUI naming
card) and stored durably. Old configs without the key load with the
default. Injected as the first system message of every provider request
(as quoted metadata, never an instruction); subagents get distinct
`subagent:<role>:<id>` labels and must not claim the primary name.
`remy identity` shows the current name plus the exact system block the
agent receives; `remy identity "New Name"` renames (validated: trimmed,
non-empty, single line, max 48 chars; applies to future conversations,
history untouched).

Orchestration (`[orchestration]`, default OFF): `enabled` (false),
`max_parallel` (4), `max_tasks` (32), `max_retries` (2), `max_replans`
(3). When OFF, new chats use the normal single-agent path and no swarm
is spawned. `remy orchestrate status|enable|disable`.

Routing (`[routing]`, default OFF): `auto_routing` (false),
`allow_explicit_when_off` (false), `rules` (per-category
provider/model/priority), `max_failovers` (2). When OFF, ordinary chats
use `[main]` provider/model with no heuristic substitution. `remy route
<text>` explains the decision and reason.

Budgets (`[budgets]`): `run_max_cents`, `conversation_max_cents`,
`agent_max_cents`, `request_max_cents` (0 = unlimited). Retries,
subagents, and replans count toward the same parent budget; exhaustion
stops new expensive work.

Learning (`[learning]`): `enabled` (true), `auto_apply` (false — lessons
start disabled and require explicit enable). `remy learn list` inspects.

Plugins (`[plugins]`): `dirs`, `require_approval_for_risky` (true).
Risky capabilities (shell/network/fs-write/discord/browser/subagent)
require explicit approval at execution time. `remy plugins list|validate`.

