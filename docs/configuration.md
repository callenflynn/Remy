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
