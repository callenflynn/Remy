# Hermes migration sources

- Repository: https://github.com/NousResearch/hermes-agent
- Pinned commit: https://github.com/NousResearch/hermes-agent/commit/1b8780fa5f9c33c4315534287ebe7301d225acf9
- Architecture guide: https://hermes-agent.nousresearch.com/docs/developer-guide/architecture
- Upstream project configuration: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/pyproject.toml
- Upstream README: https://raw.githubusercontent.com/NousResearch/hermes-agent/main/README.md

The architecture guide identifies the agent loop (`run_agent.py` and `agent/`), persistence (`persistence/` and `persistence_assembly.py`), tools (`tools/`), terminal backends (`terminal_backends/`), gateway (`gateway/`), cron (`cron/`), skills (`skills/`), and provider/runtime modules as core Hermes subsystems. The migration intentionally vendors the complete tree first because the upstream imports cross those boundaries.
