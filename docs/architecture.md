# Architecture — one engine

`remy-core::Engine` owns every subsystem: agent runtime, conversations,
providers, compression, memory/vault, tools, security/approvals, subagents,
messaging, MCP, browser, scheduler, store, TUI/GUI adapters, child processes.

- Tokio tasks stay inside the main process. External processes (browser,
  speech helper, sandbox, MCP stdio servers) are registered with
  `ChildSupervisor` (PID-tracked) and killed on shutdown.
- Shutdown broadcasts 12 ordered phases, then terminates owned children,
  flushes SQLite, closes DBs, releases locks. Fail-closed approvals.
- TUI and GUI are clients of the same `Engine` (in-process library). Closing
  one interface never stops the engine while another needs it.
- GUI rendering: Iced (native). This build ships the full GUI state machine
  (`remy-gui`: sidebar, streaming, context meter, compression events, memory
  graph, vault picker, approvals, diagnostics, light/dark) with a headless
  runner; enable the Iced renderer in `packaging/` for display builds.
- TUI: stdio loop with the 17 slash commands today; Ratatui widgets plug into
  the same `parse()` command model (no fork of logic).
