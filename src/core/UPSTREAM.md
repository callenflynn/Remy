# Hermes upstream

- Repository: https://github.com/NousResearch/hermes-agent
- Pinned commit: `1b8780fa5f9c33c4315534287ebe7301d225acf9`
- Vendored path: `src/core/`
- License: MIT; see `src/core/LICENSE`.

## Remy modifications

This tree is a stripped and rebranded subset of the pinned upstream commit, vendored as the Remy agent runtime. Removed upstream components:

- `acp_adapter/` (ACP/Zed editor adapter; the edit-approval hook call in `tools/calls.py` was removed and Remy enforces tool policy in its gateway pre-tool hook)
- `bots/` (bot messaging/relay runtime)
- `speech/` (TTS/STT and voice mode)
- `optional-skills/`, `locales/`, `plugin-catalog/`, `scripts/`

`SOUL.md` was rewritten as the Remy agent identity. Remaining Hermes top-level packages (`agent/`, `tools/`, `cron/`, `gateway/`, `hermes_cli/`, etc.) are used by `src/gateway/hermes_gateway.py`. Features whose optional modules were removed are not exposed by Remy's toolset mapping. Preserve `src/core/LICENSE`, this file, and `NOTICE`.
